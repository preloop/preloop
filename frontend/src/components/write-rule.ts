import { approvalRouteLabel } from '../utils/approval-route-label';
import { pageCrumb } from './page-crumb';
import { toolLabel } from '../utils/tool-label';
import {
  approvalChoice,
  approvalLabels,
  scopedPrecedence,
  memberDestination,
} from './rule-caller';
import type { CallerScope } from '../utils/rule-journey';
import { EditorSession, sameEditorGrants } from '../utils/editor-session';
import { editorProfile } from '../utils/rule-editor-review';
import { canReviewToolRule } from '../utils/rule-authority';
import { RULE_FOR_TOOL, ruleForToolHref } from '../utils/approval-question';
import { focusRulesPage } from './rule-navigation';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import type { CodePreset } from '../api';
import type { ConsoleSession } from '../console-session';
import type { ConsolePlan } from '../console-plan-api';
import { hasPermission } from '../permissions';
import { Router } from '../router';
import { planParam, planStepLink, rereadPlan } from '../utils/plan-return';
import {
  ruleReturnHref,
  expressionFor,
  operatorsFor,
  operatorWords,
} from '../utils/rule-page-draft';
import { conditionText, readCondition } from '../utils/agent-condition';
import { confirmDialog } from './confirm-dialog';
import { FormDraft } from '../controllers/form-draft';
import { complete } from '../services/form-drafts';
import { failureText, gotNoAnswer } from '../utils/save-failure';
import { ruleConflict, sameSavedRule } from './rule-conflict';
import { DirectoryError, request, focusTitle } from './tool-directory';
import {
  actions,
  boundary,
  effect,
  invalidateRules,
  minorUnits,
  refundExpression,
  routeText,
  root,
  ruleStyles,
  send,
  type Action,
  type Counts,
  type Detail,
  type Destination,
  type Draft,
  type Review,
  type NeverApplies,
  type Result,
  type Rule,
  type Tool,
} from './rule-matches';
import { originalCase, type RuleSource } from './rule-from-call';
import './approval-workflow-dialog';
import './approval-intent-setting';
import './code-rule-presets';
import './policy-generate-dialog';
import './code-protection-preview';

const value = (e: Event): string => (e.target as HTMLInputElement).value;
const checked = (e: Event): boolean => (e.target as HTMLInputElement).checked;
const blank = (): Draft => ({
  ids: [],
  pattern: '',
  source: '',
  exclude: [],
  description: '',
  is_enabled: true,
  action: 'require_approval',
  condition_expression: 'true',
  samples: [],
  remove: false,
  agent_only: false,
  widen: false,
});

/** What a person entered. Sample results and reviews are read again. */
interface TypedRule {
  data: Draft;
  selected?: Tool;
  mode: string;
  amount: string;
  field: string;
  operator: string;
  argument: string;
  sample: string;
  caller?: CallerScope;
  memberName: string;
  base?: Rule;
  place?: number;
  step: number;
  full: boolean;
}

/** Which rule form this is, whatever page it was opened from. */
const formKeys = [
  'rule',
  'operation',
  'copies',
  'tool',
  'source',
  'server',
  'tool_of',
  'agent_id',
  'from_approval',
  'fromCase',
  'proposal',
];

export function callAction(outcome: string, canSave: boolean): Draft['action'] {
  return canSave && outcome === 'approved' ? 'allow' : 'require_approval';
}

export function proposedEffect(
  result: Result,
  action: Draft['action']
): unknown {
  return html`${effect(result)}
  ${
    action === 'require_approval' && result.outcome === 'blocked'
      ? html`<small
          >Preloop cannot send this call for approval until the blocking check
          above passes.</small
        >`
      : nothing
  }`;
}

@customElement('write-rule')
export class WriteRule extends LitElement {
  static styles = [
    ...ruleStyles,
    css`
      .layout {
        display: grid;
        grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
        align-items: start;
        gap: var(--sl-spacing-medium);
      }
      .result {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
        gap: var(--sl-spacing-small);
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      .result .same {
        grid-column: 1/-1;
      }
      header footer sl-button:last-child::part(base) {
        min-width: 7rem;
      }
      .result strong {
        grid-column: 1/-1;
        font-weight: 500;
      }
      .result > div {
        overflow-wrap: anywhere;
        line-height: 1.55;
        min-width: 0;
      }
      .layout > *,
      .result > * {
        min-width: 0;
      }
      approval-intent-setting {
        margin-block: 0;
        border-top: 1px solid var(--console-hairline);
        padding-block-start: var(--sl-spacing-medium);
      }
      .order-note {
        margin: 0;
        padding: var(--sl-spacing-small);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        line-height: 1.55;
        overflow-wrap: anywhere;
      }
      .order-note strong {
        font-weight: 600;
        color: var(--sl-color-warning-700);
      }
      .order-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-x-small);
      }
      h2:focus {
        outline: none;
      }
      @media (max-width: 1199px) {
        .layout {
          grid-template-columns: 1fr;
        }
      }
      @media (max-width: 767px) {
        .result {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ];
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = location.href;
  @property({ type: Boolean }) overlay = false;
  @state() private full = false;
  @state() private step = 0;
  @state() private data = blank();
  @state() private selected?: Tool;
  @state() private detail?: Detail;
  @state() private source?: RuleSource;
  @state() private mode = 'all';
  @state() private amount = '100';
  @state() private field = '';
  @state() private operator = '==';
  @state() private argument = '';
  /** What a draft from the Preloop agent asked for, as it named it. */
  @state() private agentCondition: string | null = null;
  @state() private agentNote: string | null = null;
  @state() private sample = '';
  @state() private loading = false;
  @state() private saving = false;
  @state() private settingPending = false;
  @state() private error = '';
  @state() private review?: Review;
  @state() private previewing = false;
  @state() private writeDenied = false;
  @state() private readback: Result[] = [];
  @state() private counts?: Counts;
  @state() private workflow = false;
  @state() private optionsOpen = false;
  private memberName = '';
  @state() private receipt = '';
  @state() private savedId = '';
  /** The call cannot seed a rule. Asking again cannot change that. */
  @state() private lostCase = false;
  @state() private dirty = false;
  /** The rule as it is saved now, when somebody else changed it. */
  @state() private conflict?: { rule?: Rule };
  /** The rule and its place as this draft started from them. */
  private base?: Rule;
  private place?: number;
  private readonly draft = new FormDraft<TypedRule>(this, {
    kind: 'rule',
    read: () =>
      this.dirty && !this.receipt
        ? {
            data: { ...this.data, samples: [], sample_id: undefined },
            selected: this.selected,
            mode: this.mode,
            amount: this.amount,
            field: this.field,
            operator: this.operator,
            argument: this.argument,
            sample: this.sample,
            caller: this.callerChoice,
            memberName: this.memberName,
            base: this.base,
            place: this.place,
            step: Math.min(this.step, 1),
            full: this.full,
          }
        : undefined,
    address: () => {
      const url = new URL(this.address);
      if (this.overlay) {
        url.pathname = '/console/rules';
        url.searchParams.set('dialog', 'write');
      }
      return url.pathname + url.search;
    },
  });
  private controller?: AbortController;
  private version = 0;
  private lifetime?: EditorSession;
  private params = new URLSearchParams();
  private get caseId(): string {
    return (
      this.params.get('from_approval') || this.params.get('fromCase') || ''
    );
  }
  private callerChoice?: CallerScope;
  private get caller(): CallerScope | undefined {
    return (
      this.callerChoice ??
      (this.data.agent_only
        ? {
            kind: 'agent',
            id: this.data.agent_id || '',
            label: 'the selected agent',
          }
        : undefined)
    );
  }
  private get canOverride(): boolean {
    return hasPermission(this.session.permissions, 'manage_own_agents');
  }
  private get manager(): boolean {
    return (
      !this.writeDenied &&
      canReviewToolRule(this.session.permissions) &&
      (!this.data.agent_only || this.canOverride) &&
      (!this.caseId || this.source?.can_save === true)
    );
  }
  private get canSuggest(): boolean {
    return !!(
      this.source &&
      !this.params.has('proposal') &&
      this.source.can_propose !== false &&
      hasPermission(this.session.permissions, 'view_approvals') &&
      hasPermission(this.session.permissions, 'decide_approvals')
    );
  }
  private get canAcknowledge(): boolean {
    return !!(
      this.source &&
      this.params.get('proposal') &&
      hasPermission(this.session.permissions, 'view_approvals') &&
      hasPermission(this.session.permissions, 'manage_tools')
    );
  }
  private get edit(): boolean {
    return !!this.data.rule_id;
  }
  /** Several tools share this rule and the change is for all of them. */
  private get copies(): boolean {
    return !!this.data.copies;
  }
  private get matched(): number {
    return this.counts?.totals.Matched ?? 0;
  }
  private get back(): string {
    if (this.caseId)
      return '/console/approvals/' + encodeURIComponent(this.caseId);
    const toolOf = this.params.get('tool_of');
    if (toolOf) return '/console/approvals/' + encodeURIComponent(toolOf);
    return this.params.has('back')
      ? ruleReturnHref(this.params)
      : '/console/rules';
  }
  private get heading(): string {
    if (this.source && !this.manager) {
      if (this.canAcknowledge) return 'Review rule proposal';
      return this.canSuggest && !this.receipt
        ? 'Propose a rule from this call'
        : 'Rule from this call';
    }
    return this.caseId
      ? 'Create a rule from this call'
      : this.full
        ? 'Rule editor'
        : 'Write a rule';
  }
  private changedEditor(changes: PropertyValues<this>): boolean {
    const previous = changes.get('session');
    return (
      changes.has('address') ||
      (changes.has('session') &&
        (previous?.cache !== this.session.cache ||
          !sameEditorGrants(previous.permissions, this.session.permissions)))
    );
  }

  protected willUpdate(changes: PropertyValues<this>): void {
    if (!this.changedEditor(changes)) return;
    this.lifetime?.dispose();
    if (this.session.cache.disposed) return this.clear();
    this.lifetime = new EditorSession(
      async (active) => {
        const revision = active.revision;
        // A pending first response belongs to the previous reader. Withdraw
        // its observer before the independent profile check can yield.
        const restart = this.loading && !this.dirty;
        if (restart) this.controller?.abort();
        const profile = await editorProfile();
        if (
          !active.matches(profile) ||
          revision !== active.revision ||
          !sameEditorGrants(profile.permissions, this.session.permissions)
        )
          return false;
        if (restart) void this.start();
        return true;
      },
      () => {
        this.clear();
        this.requestUpdate();
      },
      this.session.cache
    );
    void this.start();
  }

  protected updated(changes: PropertyValues<this>): void {
    if (!this.overlay && this.changedEditor(changes)) focusRulesPage(this);
  }
  private clear(): void {
    this.draft.stop();
    this.conflict = undefined;
    this.base = undefined;
    this.place = undefined;
    ++this.version;
    this.controller?.abort();
    this.data = blank();
    this.callerChoice = undefined;
    this.writeDenied = false;
    this.selected = undefined;
    this.detail = undefined;
    this.source = undefined;
    this.step = 0;
    this.review = undefined;
    this.previewing = false;
    this.readback = [];
    this.counts = undefined;
    this.error = '';
    this.sample = '';
    this.field = '';
    this.operator = '==';
    this.argument = '';
    this.agentCondition = this.agentNote = null;
    this.mode = 'all';
    this.amount = '100';
    this.dirty = false;
    this.saving = false;
    this.settingPending = false;
    this.workflow = false;
    this.optionsOpen = false;
    this.memberName = '';
    this.receipt = '';
    this.savedId = '';
    this.lostCase = false;
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.lifetime?.dispose();
    this.clear();
  }
  private async start(): Promise<void> {
    this.clear();
    this.controller = new AbortController();
    const { signal } = this.controller;
    this.params = new URL(this.address).searchParams;
    const rule = this.params.get('rule') || '';
    const tool = this.params.get('tool') || '';
    const source = this.params.get('source') || '';
    const toolOf = this.params.get('tool_of') || '';
    const agent = this.params.get('agent_id') || undefined;
    if (!this.caseId && agent)
      this.data = { ...this.data, agent_id: agent, agent_only: true };
    this.full = !this.overlay && !this.caseId;
    this.data.source = this.params.get('server') || '';
    this.loading = true;
    try {
      if (this.caseId) {
        const proposal_id = this.params.get('proposal') || undefined;
        const result = await request<RuleSource>(
          root +
            '/case/' +
            encodeURIComponent(this.caseId) +
            (proposal_id
              ? '?proposal_id=' + encodeURIComponent(proposal_id)
              : ''),
          { signal }
        );
        if (signal.aborted) return;
        this.source = result;
        this.selected = result.tool;
        this.data = {
          ...blank(),
          action: callAction(
            result.outcome,
            result.can_save && !result.proposal_id && !proposal_id
          ),
          ids: [result.tool.id],
          original_revision: result.tool.revision,
          case_id: this.caseId,
          proposal_id,
          before: result.rule_id || undefined,
          agent_id: result.agent_id || undefined,
          agent_only: !!result.agent_id,
          workflow_id: result.workflow_id || undefined,
        };
        if (result.proposal_id) {
          this.receipt = 'Proposal waiting for an account admin.';
          this.step = 3;
        }
        if (result.tool.fields.currency && result.tool.fields.amount)
          this.mode = 'gbp';
      } else if (!this.manager)
        throw Error(
          'You cannot save a rule here. An account admin can review your access.'
        );
      else if (tool || rule || toolOf) {
        const filters: Record<string, string> = rule
          ? { rule_id: rule }
          : toolOf
            ? { tool_of: toolOf }
            : { tool, source };
        const read = this.session.cache.read<Detail>(
          { resource: root + '/detail', filters },
          (s) =>
            request(root + '/detail?' + new URLSearchParams(filters), {
              signal: s,
            }),
          signal
        );
        if (read.hit) {
          this.loadDetail(read.hit.value, rule);
          this.loading = false;
        }
        const result = await read.refresh;
        if (signal.aborted) return;
        if (!this.dirty) {
          this.loadDetail(result, rule);
          if (this.putBack()) {
            const { original_revision, rule_id } = this.data;
            if (rule_id || original_revision !== result.tool.revision)
              this.reconcile(result);
          } else if (rule && this.manager && !this.saving)
            void this.check(true);
        }
      }
      if (this.source || !(tool || rule || toolOf)) this.putBack();
    } catch (e) {
      if (!signal.aborted) {
        this.error = (e as Error).message;
        this.lostCase =
          !!this.caseId && (e as { status?: number }).status === 404;
      }
    } finally {
      if (!signal.aborted) {
        this.loading = false;
        if (this.overlay || this.caseId) void focusTitle(this);
      }
    }
  }
  /** Put a draft of this same form back. */
  private putBack(): boolean {
    if (this.receipt || !this.manager) return false;
    const typed = this.draft.begin(
      new URLSearchParams(
        formKeys.flatMap((key) => {
          const value = this.params.get(key);
          return value === null ? [] : [[key, value]];
        })
      ).toString()
    );
    if (!typed) return false;
    // The case decides what a rule from a call may do, so it is read again.
    this.data = this.source
      ? {
          ...typed.data,
          case_id: this.data.case_id,
          proposal_id: this.data.proposal_id,
          original_revision: typed.data.widen
            ? typed.data.original_revision
            : this.data.original_revision,
        }
      : typed.data;
    if (typed.selected && !this.detail) this.selected = typed.selected;
    this.mode = typed.mode;
    this.amount = typed.amount;
    this.field = typed.field;
    this.operator = typed.operator;
    this.argument = typed.argument;
    this.sample = typed.sample;
    this.callerChoice = typed.caller;
    this.memberName = typed.memberName;
    this.base = typed.base;
    this.place = typed.place;
    this.step = typed.step;
    this.full ||= typed.full;
    this.dirty = true;
    return true;
  }
  private startOver(): void {
    this.draft.finish();
    this.dirty = false;
    void this.start();
  }
  /** Fit the draft to the rules as they are saved now. Says what changed. */
  private reconcile(saved: Detail): void {
    const id = this.data.rule_id;
    const rule = id ? saved.rules.find((r) => r.id === id) : undefined;
    const stale =
      !this.copies && this.data.original_revision !== saved.tool.revision;
    this.detail = saved;
    this.selected = saved.tool;
    this.review = this.counts = undefined;
    if (id && (!rule || !sameSavedRule(rule, this.base))) {
      this.conflict = { rule };
      this.error = '';
      return;
    }
    this.rebase(rule);
    if (stale)
      this.error =
        'The rules of this tool changed. Your draft is still here. Review it again before saving.';
  }
  private rebase(rule?: Rule): void {
    const place =
      rule && !rule.caller && !this.copies
        ? this.detail!.rules.indexOf(rule)
        : undefined;
    this.data = {
      ...this.data,
      original_revision: this.copies ? undefined : this.selected?.revision,
      rule_revision: rule?.rule_revision,
      // A place nobody chose follows the saved order.
      position: this.data.position === this.place ? place : this.data.position,
    };
    this.base = rule;
    this.place = place;
  }
  /** Read what is saved now after the server refused an outdated draft. */
  private async reread(refusal: DirectoryError): Promise<void> {
    const signal = this.controller!.signal;
    const read = (filters: Record<string, string>): Promise<Detail> =>
      request<Detail>(root + '/detail?' + new URLSearchParams(filters), {
        signal,
      });
    const tool = this.selected?.id;
    const id = this.data.rule_id;
    this.error = refusal.message;
    if (!tool || this.data.widen) return;
    try {
      const saved = await (id
        ? read({ rule_id: id }).catch((e) => {
            if ((e as { status?: number }).status !== 404) throw e;
            return read({ tool });
          })
        : read({ tool }));
      if (!signal.aborted) this.reconcile(saved);
    } catch {
      // The refusal itself stays on the page, with the draft.
    }
  }
  private keepMine(): void {
    const rule = this.conflict?.rule;
    this.conflict = undefined;
    if (rule) this.rebase(rule);
    else {
      this.data = {
        ...this.data,
        rule_id: undefined,
        copies: undefined,
        keep_enabled: undefined,
        position: undefined,
      };
      this.base = this.place = undefined;
      this.rebase();
    }
    this.dirty = true;
    void this.check();
  }
  private useSaved(): void {
    const id = this.conflict?.rule?.id;
    const saved = this.detail;
    if (!id || !saved) return this.close();
    this.draft.finish();
    this.conflict = undefined;
    this.dirty = false;
    this.error = '';
    this.loadDetail(saved, id);
    this.putBack();
    void this.check(true);
    void this.focusStep();
  }
  private async focusStep(): Promise<void> {
    await this.updateComplete;
    const title = this.renderRoot
      .querySelector('sl-dialog')
      ?.shadowRoot?.querySelector<HTMLElement>('[part=title]');
    if (title) title.tabIndex = -1;
    const heading =
      this.step === 2 && !this.receipt
        ? this.renderRoot.querySelector<HTMLElement>('#comparison')
        : null;
    (
      heading ??
      title ??
      this.renderRoot.querySelector<HTMLElement>('h1')
    )?.focus({ preventScroll: !heading });
  }
  private go(step: number): void {
    this.step = step;
    this.error = '';
    this.draft.stepped();
    void this.focusStep();
  }
  private loadDetail(detail: Detail, ruleId: string): void {
    this.detail = detail;
    this.selected = detail.tool;
    const rule = detail.rules.find((r) => r.id === ruleId);
    const op = this.params.get('operation');
    this.callerChoice = rule?.caller;
    this.mode = 'all';
    this.data = {
      ...blank(),
      ids: [detail.tool.id],
      original_revision: detail.tool.revision,
      agent_id: this.params.get('agent_id') || undefined,
      agent_only: this.params.has('agent_id'),
    };
    if (rule) {
      const copies = this.params.has('copies') && !rule.caller;
      this.mode = 'expression';
      this.data = {
        ...this.data,
        description: rule.description || '',
        rule_id: rule.id,
        rule_revision: rule.rule_revision,
        // Each rule keeps its own place, and the server reads the set again.
        ...(copies
          ? {
              copies,
              original_revision: undefined,
              keep_enabled: op !== 'enable' && op !== 'disable',
            }
          : {}),
        position:
          rule.caller || copies ? undefined : detail.rules.indexOf(rule),
        agent_only: rule.caller?.kind === 'agent',
        agent_id: rule.caller?.kind === 'agent' ? rule.caller.id : undefined,
        member_only: rule.caller?.kind === 'member',
        member_decides: rule.member_decides,
        member_id: rule.caller?.kind === 'member' ? rule.caller.id : undefined,
        client_id: rule.caller?.kind === 'client' ? rule.caller.id : undefined,
        is_enabled:
          op === 'enable' ||
          (op !== 'disable' &&
            (op === 'toggle' ? !rule.is_enabled : rule.is_enabled)),
        remove: op === 'delete',
        action: rule.action,
        approval_behavior: rule.approval_behavior,
        condition_expression: rule.condition_expression || 'true',
        workflow_id: rule.approval_workflow_id || undefined,
      };
      this.base = rule;
      this.place = this.data.position;
      const money = /args\.amount > (\d+)$/.exec(
        this.data.condition_expression
      );
      if (
        money &&
        (this.data.condition_expression ===
          refundExpression(Number(money[1])) ||
          this.data.condition_expression ===
            'args.currency == "gbp" && args.amount > ' + money[1])
      ) {
        this.mode = 'gbp';
        this.amount = String(Number(money[1]) / 100);
      }
    } else if (detail.tool.fields.amount && detail.tool.fields.currency)
      this.mode = 'gbp';
  }
  /** Set the condition the agent drafted, once its tool is chosen. */
  private fillCondition = (text: string): boolean => {
    this.agentCondition = text;
    const wanted = readCondition(text);
    const type = wanted && this.selected?.fields[wanted.argument];
    if (!wanted || !type || !operatorsFor(type).includes(wanted.comparison))
      return false;
    this.mode = 'field';
    this.field = wanted.argument;
    this.operator = wanted.comparison;
    this.argument = wanted.value;
    this.patch({});
    return true;
  };
  private holdsCondition = (text: string): boolean => {
    const wanted = readCondition(text);
    return (
      !!wanted &&
      this.mode === 'field' &&
      this.field === wanted.argument &&
      this.operator === wanted.comparison &&
      (wanted.comparison === 'empty' || this.argument === wanted.value)
    );
  };
  private fillNote = (text: string): boolean => {
    if (this.agentNote === null && this.mode === 'gbp') this.mode = 'all';
    this.agentNote = text;
    return true;
  };
  /** What a draft from the agent leaves out, beside the wider choice. */
  private get draftGap(): string {
    if (this.agentNote === null && this.agentCondition === null) return '';
    const missing = [];
    if (this.agentCondition && !this.holdsCondition(this.agentCondition))
      missing.push(conditionText(this.agentCondition));
    // The server's own word for a draft that names no condition at all.
    if (this.agentNote && this.agentNote !== 'a condition')
      missing.push(this.agentNote.replace(/\.+$/u, ''));
    const gap = missing.join('; ');
    if (this.mode !== 'all') return gap ? `Not in this draft: ${gap}.` : '';
    const wide =
      this.selected || this.data.pattern
        ? 'This draft covers every call to this tool.'
        : 'This draft has no tool yet and would cover every call to it.';
    return gap
      ? `${wide} Not in it: ${gap}.`
      : `${wide} To narrow it, choose a condition here.`;
  }
  private patch(change: Partial<Draft>): void {
    ++this.version;
    this.previewing = false;
    this.data = { ...this.data, ...change };
    this.dirty = true;
    this.review = undefined;
    this.counts = undefined;
    this.error = '';
  }
  private choose(tool?: Tool): void {
    if (this.detail?.tool.id !== tool?.id) this.detail = undefined;
    this.selected = tool;
    this.field = this.argument = '';
    this.operator = '==';
    // A draft from the agent never adds an amount nobody asked for.
    const drafted = this.agentNote !== null || this.agentCondition !== null;
    this.mode =
      tool?.fields.amount && tool.fields.currency && !drafted ? 'gbp' : 'all';
    this.patch({
      ids: tool ? [tool.id] : [],
      original_revision: tool?.revision,
      pattern: '',
      source: '',
      condition_expression: 'true',
      exclude: [],
    });
  }
  private get expression(): string {
    if (this.mode === 'gbp') {
      const amount = minorUnits(this.amount);
      const lowerCase = 'args.currency == "gbp" && args.amount > ';
      return this.edit && this.data.condition_expression.startsWith(lowerCase)
        ? lowerCase + amount
        : refundExpression(amount);
    }
    if (this.mode === 'field')
      return expressionFor({
        field: this.field,
        operator: this.operator,
        value: this.argument,
        type: this.selected?.fields[this.field] || 'string',
      });
    if (this.mode === 'expression') {
      if (!this.data.condition_expression.trim())
        throw Error('Enter a condition or choose Every call.');
      return complete(this.data.condition_expression.trim());
    }
    return 'true';
  }
  /** The condition as it stands, even when it is not complete. */
  private get words(): string {
    try {
      return this.expression;
    } catch {
      return 'Not complete';
    }
  }
  private prepared(): Draft {
    const d = this.data;
    if (this.caller && !this.caller.id) throw Error('Choose a caller.');
    if (!d.ids.length && !d.pattern.trim())
      throw Error('Choose a tool or a name pattern.');
    if (this.caseId && !d.widen && d.action === 'allow')
      throw Error('Confirm the wider permission for future calls.');
    if (
      d.is_enabled &&
      !d.remove &&
      d.action === 'require_approval' &&
      !d.member_decides &&
      !d.workflow_id
    )
      throw Error('Choose an approval route.');
    let samples: Record<string, unknown>[] = [{}];
    if (this.mode === 'gbp') samples = boundary(minorUnits(this.amount));
    else if (
      this.mode === 'expression' &&
      this.selected?.fields.amount &&
      this.selected.fields.currency
    ) {
      const threshold = /args\.amount\s*>\s*(\d+)\b/.exec(
        d.condition_expression
      );
      if (threshold && d.condition_expression.includes('args.currency'))
        samples = boundary(Number(threshold[1]));
    }
    if (this.sample.trim()) {
      let input;
      try {
        input = JSON.parse(this.sample);
      } catch {
        throw Error('Use a JSON object for the sample.');
      }
      if (!input || typeof input !== 'object' || Array.isArray(input))
        throw Error('Use a JSON object for the sample.');
      samples = samples.length > 1 ? [...samples, input] : [input];
    }
    return {
      ...d,
      description: d.description.trim() || this.suggestion(),
      condition_expression: this.expression,
      approval_behavior:
        d.action === 'require_approval' ? d.approval_behavior : undefined,
      member_decides:
        (d.action === 'require_approval' &&
          d.member_only &&
          d.member_decides) ||
        undefined,
      workflow_id:
        d.action === 'require_approval' && !d.member_decides
          ? d.workflow_id
          : undefined,
      samples,
    };
  }
  private suggestion(): string {
    return this.mode === 'gbp' && this.data.action === 'require_approval'
      ? 'Refunds over £' + this.amount + ' need approval'
      : actions[this.data.action] +
          ' · ' +
          (this.selected?.name || this.data.pattern);
  }
  private writeError(error: unknown, sent = false): void {
    this.error = failureText(error, sent);
    if (
      error instanceof DirectoryError &&
      error.status === 403 &&
      !this.receipt
    ) {
      this.writeDenied = true;
      this.review = undefined;
      this.step = 0;
    }
  }
  private async check(background = false): Promise<void> {
    if (this.saving || !this.manager) return;
    const version = ++this.version;
    this.error = '';
    this.saving = !background;
    this.previewing = true;
    const signal = this.controller!.signal;
    let focus = false;
    try {
      const draft = this.prepared();
      const pair = await this.lifetime?.read(() =>
        Promise.all([
          send<Review>('/review', draft, signal),
          send<Counts>('/review?count=true', { ...draft, samples: [] }, signal),
        ])
      );
      if (!pair || signal.aborted || version !== this.version || !this.manager)
        return;
      const [review, counts] = pair;
      if (review.revision !== counts.revision)
        throw Error('Matches changed. Check them again.');
      this.data = draft;
      this.review = review;
      this.counts = counts;
      this.step = 2;
      focus = !background;
    } catch (e) {
      if (!signal.aborted && this.version === version) {
        this.writeError(e);
        if (e instanceof DirectoryError && e.status === 409)
          await this.reread(e);
      }
    } finally {
      if (!signal.aborted) {
        if (this.version === version) this.previewing = false;
        if (!background) this.saving = false;
      }
    }
    // The form cannot take focus while it is inert.
    if (focus && !signal.aborted) {
      this.draft.stepped();
      await this.focusStep();
    }
  }
  private async save(): Promise<void> {
    if (!this.manager || !this.review || this.saving) return;
    const reviewed = this.review;
    const signal = this.controller!.signal;
    const draft = this.data;
    if (
      draft.remove &&
      !(await confirmDialog({
        title: this.copies
          ? 'Delete this rule on ' + this.toolCount + '?'
          : 'Delete this rule?',
        message: 'Future calls will use the remaining checks and defaults.',
        confirmLabel: 'Delete ' + this.ruleCount,
        variant: 'danger',
      }))
    )
      return;
    if (
      !(await this.lifetime?.verified()) ||
      signal.aborted ||
      this.saving ||
      !this.manager ||
      this.review !== reviewed
    )
      return;
    this.saving = true;
    this.error = '';
    try {
      const result = await request<{ ids: string[] }>(root + '/apply', {
        method: 'POST',
        body: JSON.stringify({
          ...draft,
          samples: [],
          revision: reviewed.revision,
        }),
        signal,
        noReplay: true,
      });
      if (!(await this.lifetime?.verified()) || signal.aborted) return;
      invalidateRules(this.session);
      this.dirty = false;
      this.draft.finish();
      this.savedId = result.ids[0];
      this.step = 3;
      this.draft.stepped();
      void this.focusStep();
      this.receipt = draft.remove
        ? result.ids.length > 1
          ? result.ids.length + ' rules deleted.'
          : 'Rule deleted.'
        : 'Rule saved. Verification pending.';
      this.dispatchEvent(new CustomEvent('rule-saved'));
      if (
        !draft.remove &&
        !draft.agent_only &&
        !draft.client_id &&
        !draft.member_only
      ) {
        const saved = await request<Detail>(
          root + '/detail?rule_id=' + encodeURIComponent(this.savedId),
          { signal }
        );
        if (!(await this.lifetime?.verified()) || signal.aborted) return;
        this.detail = saved;
        const row = saved.rules.find((r) => r.id === this.savedId);
        if (
          row &&
          row.action === draft.action &&
          (row.approval_workflow_id || undefined) === draft.workflow_id &&
          (draft.keep_enabled || row.is_enabled === draft.is_enabled) &&
          row.condition_expression === draft.condition_expression
        ) {
          this.receipt =
            (result.ids.length > 1
              ? result.ids.length + ' rules saved. First rule verified.'
              : 'Rule saved and verified.') +
            (saved.case ? '' : ' Waiting for a real call.');
        }
      } else if (!draft.remove && draft.member_only)
        this.receipt = 'Member override saved. Waiting for a real call.';
      else if (!draft.remove && draft.client_id)
        this.receipt = 'Client override saved. Waiting for a real call.';
      else if (!draft.remove && draft.agent_only)
        this.receipt = 'Agent override saved. Waiting for a real call.';
      const blocked = draft.remove ? null : reviewed.never_applies;
      if (blocked) this.receipt = 'Rule saved. ' + this.neverApplies(blocked);
      const verified = await send<{ results: Result[] }>(
        '/verify',
        { ...draft, sample_id: reviewed.sample_id },
        signal
      );
      if (!(await this.lifetime?.verified()) || signal.aborted) return;
      this.readback = verified.results;
      if (
        !blocked &&
        this.readback.length &&
        this.receipt.includes('verified') &&
        // A native tool has no test call that could name its rule.
        this.readback.every((row) => row.rule_id !== undefined) &&
        !this.readback.some((row) => row.rule_id === this.savedId)
      )
        // Read back, but the test call met another rule or none.
        this.receipt = this.readback.some((row) => row.rule_id)
          ? 'Rule saved. Another rule decided the test call below, so this one is not tested yet.'
          : 'Rule saved. It did not decide the test call below, so it is not tested yet.';
      if (
        !blocked &&
        (this.readback.length !== reviewed.comparison.length ||
          this.readback.some(
            (row, i) =>
              row.outcome !== reviewed.comparison[i].proposed.outcome ||
              row.workflow?.id !== reviewed.comparison[i].proposed.workflow?.id
          ))
      ) {
        this.receipt =
          'Saved. The current result differs from the preview. Check the active rules and routing.';
      }
      if (this.overlay && !draft.remove) this.plan = await rereadPlan();
    } catch (e) {
      if (!signal.aborted) {
        this.writeError(e, !this.receipt);
        // Without an answer the review still holds. A refusal needs a new one.
        if (!gotNoAnswer(e)) this.review = undefined;
        if (e instanceof DirectoryError && e.status === 409 && !this.receipt)
          await this.reread(e);
      }
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  }
  /** Why this rule would not decide any call, in one sentence each. */
  private neverApplies(blocked: NeverApplies): string {
    const where =
      blocked.of > 1
        ? ` on ${blocked.tools} of ${blocked.of} tools, such as ${blocked.tool}`
        : '';
    return `This rule will never apply${where}. “${blocked.rule.description}” answers its calls first.`;
  }
  private get canGoFirst(): boolean {
    return !this.caller && !this.copies;
  }
  /** The warning, with the two ways to make the rule count. */
  private order(review: Review): unknown {
    const blocked = review.never_applies;
    if (!blocked)
      return review.silences?.length
        ? html`<p class="order-note" data-rule-silences>
            This rule answers first, so
            ${review.silences.map((rule) => rule.description).join(', ')} will
            never apply.
          </p>`
        : nothing;
    return html`<div class="order-note" role="alert" data-never-applies>
      <strong>${this.neverApplies(blocked)}</strong>
      <div class="order-actions">
        ${
          this.canGoFirst
            ? html`<sl-button
                size="small"
                data-put-first
                @click=${() => {
                  this.patch({ position: 0 });
                  void this.check();
                }}
                >Put mine first</sl-button
              >`
            : nothing
        }
        <sl-button
          size="small"
          data-edit-existing
          href=${'/console/rules/edit?rule=' + encodeURIComponent(blocked.rule.id)}
          >Edit the existing rule</sl-button
        >
      </div>
    </div>`;
  }
  private async proposal(close = false): Promise<void> {
    if (this.saving || !this.source || this.controller?.signal.aborted) return;
    const acknowledge = this.canAcknowledge;
    const id = this.params.get('proposal') || this.source.proposal_id;
    if (
      close
        ? !id || (this.params.has('proposal') && !acknowledge)
        : !this.canSuggest
    )
      return;
    const signal = this.controller!.signal;
    this.saving = true;
    try {
      if (!(await this.lifetime?.verified()) || signal.aborted) return;
      const result = await request<{ id: string }>(
        root +
          (close
            ? '/proposal/' + id + '/close?withdraw=' + !acknowledge
            : '/case/' + encodeURIComponent(this.caseId) + '/proposal'),
        { method: 'POST', body: '{}', signal, noReplay: true }
      );
      if (!(await this.lifetime?.verified()) || signal.aborted) return;
      if (this.source) this.source = { ...this.source, proposal_id: result.id };
      this.receipt = close
        ? acknowledge
          ? 'Proposal reviewed.'
          : 'Proposal withdrawn.'
        : 'Proposal waiting for an account admin.';
      this.session.cache.invalidate('inbox', 'home');
      this.step = 3;
    } catch (e) {
      if (!signal.aborted) this.error = (e as Error).message;
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  }
  /** `discard` is the Cancel button. Every other way out keeps the draft. */
  private close(discard = false): void {
    if (discard) this.draft.finish();
    else this.draft.setAside();
    this.clear();
    if (this.overlay) this.dispatchEvent(new CustomEvent('close'));
    else Router.go(this.back);
  }
  private verifyAuthor = async (): Promise<boolean> =>
    !!(await this.lifetime?.verified()) &&
    this.manager &&
    !this.caller &&
    !this.saving;

  private inspection(): unknown {
    const tool = this.selected;
    const d = this.data;
    if (
      !tool ||
      tool.source !== 'mcp' ||
      tool.unavailable ||
      !tool.name ||
      this.params.has('rule') ||
      this.caseId ||
      this.caller ||
      d.agent_id ||
      d.agent_only ||
      d.client_id ||
      d.member_only ||
      d.pattern ||
      d.exclude.length ||
      d.ids.length !== 1 ||
      d.ids[0] !== tool.id ||
      !hasPermission(this.session.permissions, 'view_tools') ||
      !hasPermission(this.session.permissions, 'view_policies') ||
      !this.manager
    )
      return nothing;
    // The directory key is server/upstream. Suggestions use the exposed name.
    const separator = tool.id.indexOf('/');
    if (separator <= 0 || separator === tool.id.length - 1) return nothing;
    return keyed(
      tool.id,
      html`${
          tool.source_name &&
          !d.member_id &&
          !this.params.has('tool_of') &&
          !this.saving
            ? html`<policy-generate-dialog
                .scopeServer=${tool.source_name}
                .scopeTool=${tool.name}
                .freeFormCode=${!!tool.inspection_profile || (['execute_sql', 'run_sql', 'execute_query', 'run_query', 'query'].includes(tool.id.slice(separator + 1)) && ['query', 'sql', 'statement'].some((field) => field in tool.fields))}
                .verifyEditor=${this.verifyAuthor}
                @policy-saved=${() => {
                  this.dirty = false;
                  this.step = 3;
                  this.receipt = 'Reviewed rules saved.';
                  invalidateRules(this.session);
                  this.dispatchEvent(new CustomEvent('rule-saved'));
                }}
              ></policy-generate-dialog>`
            : nothing
        }
        ${
          tool.inspection_profile
            ? keyed(
                tool.revision,
                html`<code-protection-preview
                  .toolId=${tool.id}
                  .toolName=${tool.name}
                  .profile=${tool.inspection_profile}
                  .session=${this.session}
                ></code-protection-preview>`
              )
            : nothing
        }
        <code-rule-presets
          .scriptProfile=${tool.inspection_profile}
          .session=${this.session}
          .editorSession=${this.lifetime}
          .serverId=${tool.id.slice(0, separator)}
          .toolName=${tool.name}
          .verify=${(preset: CodePreset) => this.verifyPreset(tool, preset)}
          @code-rules-added=${() => {
            this.patch({});
            invalidateRules(this.session);
            this.dispatchEvent(new CustomEvent('rule-saved'));
          }}
        ></code-rule-presets>`
    );
  }
  private async verifyPreset(tool: Tool, preset: CodePreset): Promise<boolean> {
    const signal = this.controller!.signal;
    const saved = await this.lifetime?.read(() =>
      request<Detail>(
        root + '/detail?' + new URLSearchParams({ tool: tool.id }),
        { signal }
      )
    );
    if (
      !saved ||
      signal.aborted ||
      this.selected !== tool ||
      saved.tool.id !== tool.id ||
      saved.tool.name !== tool.name ||
      saved.tool.unavailable
    )
      return false;
    const positions = preset.rules.map((rule) =>
      saved.rules.findIndex(
        (r) =>
          !r.caller &&
          r.is_enabled &&
          r.action === rule.action &&
          (r.condition_expression || 'true') === rule.expression
      )
    );
    if (
      !positions.length ||
      positions.some(
        (position, i) => position < 0 || (i > 0 && position <= positions[i - 1])
      )
    )
      return false;
    if (
      preset.rules.some((r) => r.enable_fetch_inspection) &&
      saved.tool.inspection_profile !== 'fetch'
    )
      return false;
    this.detail = saved;
    this.selected = saved.tool;
    this.patch({ original_revision: saved.tool.revision });
    return true;
  }
  private match(): unknown {
    const d = this.data;
    const fields = this.selected?.fields || {};
    const type = fields[this.field] || 'string';
    const scoped =
      this.detail?.tool.id === this.selected?.id && !this.edit
        ? this.detail?.rules.filter((r) => r.caller)
        : undefined;
    return html`<div class="fields">
      ${
        scoped?.length
          ? html`<section aria-label="Caller rules">
              <h2>Caller rules</h2>
              ${scoped.map((rule) => {
                const href =
                  '/console/rules/edit?' +
                  new URLSearchParams({ rule: rule.id, back: this.back });
                return html`<p>
                  Only ${rule.caller!.label} · ${actions[rule.action]}
                  <a href=${href}>Edit rule</a>
                  <a href=${href + '&operation=delete'}>Delete</a>
                </p>`;
              })}
            </section>`
          : nothing
      }
      ${
        !this.edit && (!this.source || d.widen)
          ? html`<rule-picker
                data-agent-field="tool"
                .session=${this.session}
                .source=${this.params.get('server') || ''}
                .selected=${this.selected?.id || ''}
                .selectedName=${this.selected ? toolLabel(this.selected) : ''}
                @choose=${(e: CustomEvent<Tool>) => this.choose(e.detail)}
              ></rule-picker>
              <details ?open=${!!d.pattern}>
                <summary>Match a class of tools</summary>
                <label
                  >Tool name pattern<input
                    placeholder="*_refund"
                    .value=${d.pattern}
                    @input=${(e: Event) => {
                      this.selected = undefined;
                      this.mode = 'all';
                      this.patch({
                        pattern: value(e),
                        ids: [],
                        original_revision: undefined,
                        exclude: [],
                      });
                    }}
                /></label>
                <small
                  >Use * across servers. New tools stay excluded until you
                  review them.</small
                >
                <label
                  >Source<select
                    .value=${d.source}
                    @change=${(e: Event) => this.patch({ source: value(e) })}
                  >
                    ${this.params.get('server') ? html`<option value=${this.params.get('server')!} ?selected=${d.source === this.params.get('server')}>This server</option>` : nothing}
                    <option value="">All sources</option>
                    <option value="mcp">Servers</option>
                    <option value="agent">Native tools</option>
                    <option value="builtin">Preloop</option>
                  </select></label
                >
              </details>`
          : html`<div>
              <small>${this.copies ? 'Tools' : 'Tool'}</small>${
                this.copies
                  ? html`<strong
                        >${this.counts ? this.toolCount + ' with this rule' : 'Every tool with this rule'}</strong
                      ><small
                        >The change is saved on all of them. To change one tool,
                        open the rule in the list.</small
                      >`
                  : html`<strong
                      >${this.selected?.source_name} ·
                      ${this.selected && toolLabel(this.selected)}</strong
                    >`
              }
            </div>`
      }
      ${this.inspection()}
      ${d.exclude.length ? html`<button @click=${() => this.patch({ exclude: [] })}>Restore ${d.exclude.length} exclusions</button>` : nothing}
      ${
        this.caseId
          ? html`<label class="check"
              ><input
                type="checkbox"
                .checked=${d.widen}
                @change=${(e: Event) => {
                  if (!checked(e)) this.choose(this.source?.tool);
                  this.patch({ widen: checked(e) });
                }}
              />Allow a wider scope for future calls</label
            >`
          : nothing
      }
      ${
        !this.edit
          ? html`<rule-caller
              .agents=${this.canOverride && hasPermission(this.session.permissions, 'view_agents')}
              .caller=${this.caller}
              @caller-change=${(e: CustomEvent<CallerScope | undefined>) => {
                const caller = e.detail;
                this.callerChoice = caller;
                this.patch({
                  agent_only: caller?.kind === 'agent',
                  agent_id: caller?.kind === 'agent' ? caller.id : undefined,
                  client_id: caller?.kind === 'client' ? caller.id : undefined,
                  member_only: caller?.kind === 'member',
                  member_decides: undefined,
                  member_id: caller?.kind === 'member' ? caller.id : undefined,
                  position: undefined,
                });
              }}
            ></rule-caller>`
          : this.caller
            ? html`<p>Only ${this.caller.label}</p>`
            : nothing
      }
      <div
        class="fields"
        data-agent-field="condition"
        .fillFromAgent=${this.fillCondition}
        .holdsFromAgent=${this.holdsCondition}
      >
        <label
          >When<select
            .value=${this.mode}
            @change=${(e: Event) => {
              this.mode = value(e);
              this.patch({});
            }}
          >
            <option value="all" ?selected=${this.mode === 'all'}>
              Every call
            </option>
            ${fields.amount && fields.currency ? html`<option value="gbp" ?selected=${this.mode === 'gbp'}>GBP amount above</option>` : nothing}
            ${Object.keys(fields).length ? html`<option value="field" ?selected=${this.mode === 'field'}>An argument matches</option>` : nothing}
            <option value="expression" ?selected=${this.mode === 'expression'}>
              Condition expression
            </option>
          </select></label
        >
        ${
          this.mode === 'gbp'
            ? html`<label
                  >Amount above (£)<input
                    inputmode="decimal"
                    .value=${this.amount}
                    @input=${(e: Event) => {
                      this.amount = value(e);
                      this.patch({});
                    }}
                /></label>
                <small>Currency must be GBP. ${this.units()}</small>`
            : this.mode === 'expression'
              ? html`<label
                  >Condition<textarea
                    .value=${d.condition_expression}
                    @input=${(e: Event) => this.patch({ condition_expression: value(e) })}
                  ></textarea>
                </label>`
              : this.mode === 'field'
                ? html`<div class="grid">
                      <label
                        >Field<select
                          @change=${(e: Event) => {
                            this.field = value(e);
                            this.operator = '==';
                            this.argument = '';
                            this.patch({});
                          }}
                        >
                          <option value="">Choose a field</option>
                          ${Object.keys(fields).map((k) => html`<option ?selected=${this.field === k}>${k}</option>`)}
                        </select></label
                      >
                      <label
                        >Comparison<select
                          @change=${(e: Event) => {
                            this.operator = value(e);
                            this.patch({});
                          }}
                        >
                          ${operatorsFor(type).map((op) => html`<option value=${op} ?selected=${op === this.operator}>${operatorWords[op]}</option>`)}
                        </select></label
                      >
                    </div>
                    ${
                      this.operator === 'empty'
                        ? nothing
                        : html`<label
                            >Value (${type})<input
                              .value=${this.argument}
                              @input=${(e: Event) => {
                                this.argument = value(e);
                                this.patch({});
                              }}
                          /></label>`
                    }`
                : nothing
        }
      </div>
      <p
        role="status"
        data-testid="rule-draft-gap"
        data-agent-field="not_covered"
        data-agent-plain
        ?hidden=${!this.draftGap}
        .fillFromAgent=${this.fillNote}
      >
        ${this.draftGap}
      </p>
    </div>`;
  }
  private get toolCount(): string {
    return this.matched + (this.matched === 1 ? ' tool' : ' tools');
  }
  private get ruleCount(): string {
    return this.copies && this.matched > 1 ? this.matched + ' rules' : 'rule';
  }
  private units(): string {
    try {
      return minorUnits(this.amount) + ' minor units.';
    } catch {
      return 'Use pounds and up to two decimal places.';
    }
  }
  private decision(): unknown {
    const d = this.data;
    return html`<div class="fields">
      <label
        >Decision<select
          @change=${(e: Event) => this.patch({ action: value(e) as Action })}
        >
          ${Object.entries(actions).map(
            ([id, label]) =>
              html`<option value=${id} ?selected=${d.action === id}>
                ${label}
              </option>`
          )}
        </select></label
      >
      ${
        d.action === 'require_approval'
          ? !hasPermission(this.session.permissions, 'view_approvals')
            ? html`<p>You need approval access to choose a route.</p>`
            : html`${approvalChoice(d.approval_behavior, (approval_behavior) => this.patch({ approval_behavior }))}
              ${
                d.member_only
                  ? html`<label
                      >Who decides?<select
                        @change=${(event: Event) => this.patch({ member_decides: value(event) === 'member', workflow_id: undefined })}
                      >
                        <option value="workflow" ?selected=${!d.member_decides}>
                          An approval route
                        </option>
                        <option value="member" ?selected=${d.member_decides}>
                          ${memberDestination}
                        </option>
                      </select></label
                    >`
                  : nothing
              }
              ${
                d.member_decides
                  ? html`<small
                      >Sent to this member’s Inbox and personal notifications
                      according to their preferences.</small
                    >`
                  : html`<rule-picker
                        kind="workflows"
                        ?suggest=${!this.edit}
                        label=${d.member_only ? 'Approval route' : 'Who decides?'}
                        placeholder="Choose an approval route"
                        .session=${this.session}
                        .selected=${d.workflow_id || ''}
                        @choose=${(e: CustomEvent<Destination>) => this.patch({ workflow_id: e.detail?.id })}
                      ></rule-picker>
                      <div class="links">
                        ${hasPermission(this.session.permissions, 'manage_approval_routes') ? html`<sl-button size="small" @click=${() => (this.workflow = true)}>Create route</sl-button>` : nothing}<a
                          href="/console/inbox/approval-routes"
                          target="_blank"
                          rel="noopener"
                          >Approval routes</a
                        >
                      </div>`
              }`
          : nothing
      }
      ${
        d.action === 'require_approval' &&
        !d.remove &&
        (this.selected || d.pattern) &&
        this.selected?.source !== 'agent' &&
        d.source !== 'agent' &&
        this.manager &&
        hasPermission(this.session.permissions, 'view_policies') &&
        !this.workflow
          ? html`<approval-intent-setting
              plain
              .session=${this.session}
            ></approval-intent-setting>`
          : nothing
      }
      <label
        >Rule name<input
          data-agent-field="description"
          .placeholder=${this.suggestion()}
          .value=${d.description}
          @input=${(e: Event) => this.patch({ description: value(e) })}
      /></label>
      <details
        ?open=${this.optionsOpen}
        @toggle=${(e: Event) => (this.optionsOpen = (e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>More options</summary>
        ${this.optionsOpen && !this.caller && hasPermission(this.session.permissions, 'view_agents') ? html`<rule-picker kind="agents" label="Test as agent" placeholder="No agent selected" .session=${this.session} .selected=${d.agent_id || ''} @choose=${(e: CustomEvent) => this.patch({ agent_id: e.detail?.id, member_id: undefined })}></rule-picker>` : nothing}
        ${
          this.optionsOpen &&
          !this.caller &&
          !d.agent_id &&
          hasPermission(this.session.permissions, 'view_users') &&
          hasPermission(this.session.permissions, 'manage_account')
            ? html`<rule-picker
                kind="members"
                label="Test as a member"
                placeholder="Test as yourself"
                .session=${this.session}
                .selected=${d.member_id || ''}
                .selectedName=${this.memberName}
                @choose=${(e: CustomEvent) => {
                  this.memberName = e.detail?.name || '';
                  this.patch({ member_id: e.detail?.id });
                }}
              ></rule-picker>`
            : nothing
        }
        ${
          this.copies
            ? html`<label
                >After saving<select
                  @change=${(e: Event) =>
                    this.patch({
                      keep_enabled: value(e) === 'keep',
                      is_enabled: value(e) !== 'off',
                    })}
                >
                  <option value="keep" ?selected=${d.keep_enabled}>
                    Each rule stays on or off as it is
                  </option>
                  <option
                    value="on"
                    ?selected=${!d.keep_enabled && d.is_enabled}
                  >
                    All on
                  </option>
                  <option
                    value="off"
                    ?selected=${!d.keep_enabled && !d.is_enabled}
                  >
                    All off
                  </option>
                </select></label
              >`
            : html`<label class="check"
                ><input
                  type="checkbox"
                  .checked=${d.is_enabled}
                  @change=${(e: Event) => this.patch({ is_enabled: checked(e) })}
                />Enable when saved</label
              >`
        }
        ${
          !this.caller && !this.copies
            ? html`<label
                >Order<select
                  @change=${(e: Event) => this.patch({ position: value(e) === '' ? undefined : Number(value(e)) })}
                >
                  <option value="">
                    ${this.edit ? 'Keep current order' : 'After existing rules'}
                  </option>
                  <option value="0" ?selected=${d.position === 0}>First</option>
                  ${this.detail?.rules.filter((r) => !r.caller && r.id !== d.rule_id).map((r, i) => html`<option value=${i + 1} ?selected=${d.position === i + 1}>After ${r.description || r.action}</option>`)}
                </select></label
              >`
            : nothing
        }
        <label
          >Test a call with sample arguments<textarea
            placeholder="{}"
            .value=${this.sample}
            @input=${(e: Event) => {
              this.sample = value(e);
              this.patch({});
            }}
          ></textarea>
        </label>
        <small
          >Use sample values only. No call runs and no notice is sent.</small
        >
      </details>
    </div>`;
  }
  private preview(): unknown {
    const review = this.review;
    return html`<div class="fields">
      <h2 tabindex="-1" id="comparison">What this allows</h2>
      ${
        this.previewing && !review
          ? html`<div aria-busy="true">
              ${[1, 2, 3].map(() => html`<sl-skeleton effect="none"></sl-skeleton>`)}
            </div>`
          : !review || !this.counts
            ? html`<p>
                Check matches to compare the saved decision with your draft.
              </p>`
            : html` <p>
                  ${this.data.remove ? 'Delete' : this.data.is_enabled || this.data.keep_enabled ? 'Save' : 'Disable'}
                  ${this.data.description} ·
                  ${toolLabel({ name: review.sample, source: review.sample_id?.split('/')[0] })}
                </p>
                <small
                  >${this.caller ? 'Only ' + this.caller.label + ' · Before general rules' : this.data.agent_id ? 'All callers · Testing as the selected agent' : this.data.member_id ? 'All callers · Testing as ' + this.memberName : 'All callers · Testing as you'}
                  ·
                  ${this.data.approval_behavior && this.data.action === 'require_approval' ? approvalLabels[this.data.approval_behavior] : actions[this.data.action]}${this.source ? ' · Original case ' + this.source.outcome + ' and unchanged' : ''}</small
                >
                ${this.caller ? html`<small>${scopedPrecedence}</small>` : nothing}
                ${this.order(review)}
                ${this.data.member_decides && this.data.action === 'require_approval' ? html`<small>Decided by ${this.caller?.label === 'Me' ? review.route?.reviewers || 'you' : this.caller?.label}</small>` : nothing}
                ${review.route ? html`<small>${approvalRouteLabel(review.route.name)} · ${routeText(review.route)}</small>` : nothing}
                <rule-matches
                  .draft=${this.data}
                  .review=${review}
                  .counts=${this.counts}
                  @exclude=${(e: CustomEvent<string>) => {
                    this.patch({ exclude: [...this.data.exclude, e.detail] });
                    this.step = 1;
                  }}
                  @sample=${(e: CustomEvent<string>) => {
                    this.patch({ sample_id: e.detail });
                    void this.check();
                  }}
                ></rule-matches>
                ${review.order?.length ? html`<small>Order · ${review.order.join(' → ')}</small>` : html`<small>No active rule. Account defaults still apply.</small>`}
                ${review.comparison.map(
                  (pair, i) =>
                    html`<div class="result">
                      <strong>${this.sampleLabel(i)}</strong>
                      ${
                        this.unchanged(pair.saved, pair.proposed)
                          ? html`<div class="same">
                              <small>Saved and proposed</small
                              >${proposedEffect(pair.proposed, this.data.action)}
                            </div>`
                          : html`<div>
                                <small>Saved</small>${effect(pair.saved)}
                              </div>
                              <div>
                                <small>Proposed</small
                                >${proposedEffect(pair.proposed, this.data.action)}
                              </div>`
                      }
                    </div>`
                )}
                <small
                  >No call ran. Device checks and upstream permissions still
                  apply.</small
                >`
      }
    </div>`;
  }
  private unchanged(saved: Result, proposed: Result): boolean {
    return (
      saved.reason === proposed.reason &&
      saved.outcome === proposed.outcome &&
      saved.if_signed_in === proposed.if_signed_in &&
      saved.workflow?.revision === proposed.workflow?.revision &&
      saved.workflow?.id === proposed.workflow?.id
    );
  }
  private sampleLabel(i: number): string {
    const sample = this.data.samples[i];
    if (i === 4 && this.data.samples.length >= 5) return 'Missing currency';
    if (this.data.samples.length >= 5 && i < 5)
      return (
        (sample.currency
          ? sample.currency === 'gbp'
            ? 'GBP'
            : String(sample.currency).toUpperCase()
          : 'Missing currency') +
        ' · ' +
        (Number(sample.amount) / 100).toFixed(2)
      );
    return this.sample ? 'Your sample' : 'Any call';
  }
  private next(): void {
    if (!this.manager || this.controller?.signal.aborted) return;
    if (this.step === 2 && this.review) {
      void this.save();
      return;
    }
    if (this.full || this.step >= 1) {
      void this.check();
      return;
    }
    if (!this.caseId && !this.data.ids.length && !this.data.pattern) {
      this.error = 'Choose a tool or a name pattern.';
      return;
    }
    this.go(1);
  }
  /** The plan as it stands after this rule was saved. */
  @state() private plan?: ConsolePlan;
  private controls(): unknown {
    const plan = this.overlay ? planParam() : '';
    const done = !!this.receipt;
    const agent = plan && done ? planStepLink(this.plan, 'connect') : '';
    const busy = this.saving || this.settingPending;
    return html`<footer class=${this.overlay ? '' : 'page-actions'}>
      <sl-button
        size="small"
        ?disabled=${busy}
        @click=${() => {
          if (!this.full && !done && this.step) {
            this.review = undefined;
            this.go(this.step - 1);
          } else this.close(true);
        }}
        >${!this.full && !done && this.step ? 'Back' : done ? 'Close' : 'Cancel'}</sl-button
      >
      ${
        !done && !this.full && this.manager && this.step < 2
          ? html`<sl-button
              size="small"
              ?disabled=${busy}
              @click=${() => {
                this.full = true;
                void this.focusStep();
              }}
              >Open editor</sl-button
            >`
          : nothing
      }
      ${
        done
          ? this.savedId
            ? html`<sl-button
                  size="small"
                  variant=${agent ? 'default' : 'primary'}
                  href=${plan ? '/console?outcome=' + plan : '/console/rules'}
                  @click=${(e: Event) => {
                    if (!plan) return;
                    e.preventDefault();
                    this.close();
                  }}
                  >${plan ? 'Back to plan' : 'View rules'}</sl-button
                >${agent ? html`<sl-button size="small" variant="primary" data-next href=${agent}>Connect an agent</sl-button>` : nothing}`
            : nothing
          : !this.manager && !this.canSuggest
            ? nothing
            : html`<sl-button
                size="small"
                variant=${this.review && this.data.remove ? 'danger' : 'primary'}
                ?outline=${!!this.review && this.data.remove}
                ?disabled=${this.loading || busy || !!this.conflict}
                @click=${this.manager ? this.next : () => this.proposal()}
                >${this.saving ? 'Checking…' : !this.manager ? 'Propose rule' : this.review ? (this.data.remove ? 'Delete ' : 'Save ') + this.ruleCount : this.full || this.step >= 1 ? 'Review rule' : 'Continue'}</sl-button
              >`
      }
    </footer>`;
  }
  private recentCalls(): unknown {
    if (
      !this.savedId ||
      this.data.remove ||
      !this.selected ||
      !hasPermission(this.session.permissions, 'view_audit_logs')
    )
      return nothing;
    const params = new URLSearchParams({ tool_name: this.selected.name });
    if (this.caller?.kind === 'member') params.set('user_id', this.caller.id);
    if (this.caller?.kind === 'agent') params.set('agent', this.caller.label);
    return html`<p>
      <a href=${'/console/audit?' + params} target="_blank" rel="noopener"
        >Check recent calls in Audit</a
      >
    </p>`;
  }
  private body(): unknown {
    if (this.loading)
      return html`<div aria-busy="true" class="fields" data-skeleton-facts>
        ${[1, 2, 3, 4].map(() => html`<sl-skeleton data-skeleton-row effect="none"></sl-skeleton>`)}
      </div>`;
    if (
      (this.caseId && !this.source) ||
      (!this.manager && !this.source) ||
      (this.params.has('rule') && !this.detail)
    )
      return nothing;
    if (this.receipt)
      return html`<div class="surface" role="status">
        ${this.receipt}${this.recentCalls()}
        ${this.readback.map((row, i) => html`<div class="line"><strong>${this.sampleLabel(i)}</strong>${effect(row)}</div>`)}
        ${this.detail?.case && !this.data.remove && !this.caller ? html`<p><a href=${'/console/approvals/' + this.detail.case.id}>Open first matching approval</a></p>` : nothing}
        ${this.source?.proposal_id && !this.params.has('proposal') ? html`<sl-button size="small" @click=${() => this.proposal(true)}>Withdraw pending proposal</sl-button>` : nothing}
      </div>`;
    if (this.source && (!this.manager || (this.step === 0 && !this.full)))
      return originalCase(this.caseId, {
        ...this.source,
        can_save: this.manager,
        can_propose: this.canSuggest,
      });
    if (this.full)
      return html`<div class="layout">
        <div class="surface fields">
          <h2>When to ask</h2>
          ${this.match()}${this.decision()}
        </div>
        <div class="surface">${this.preview()}</div>
      </div>`;
    if (this.step === 2) return this.preview();
    return html`<div class="fields">
      ${this.step === 0 || this.caseId ? this.match() : nothing}${this.step === 1 ? this.decision() : nothing}
    </div>`;
  }
  render(): unknown {
    if (
      !this.session?.enabled ||
      this.session.cache.disposed ||
      !this.lifetime?.current
    )
      return nothing;
    const sheet = this.overlay || this.caseId;
    const workflow =
      this.workflow && this.manager
        ? html`<approval-workflow-dialog
            open
            reviewed
            @saved=${(e: CustomEvent) => {
              invalidateRules(this.session);
              this.patch({ workflow_id: e.detail.policy.id });
            }}
            @close=${(e: Event) => {
              e.stopPropagation();
              this.workflow = false;
            }}
          ></approval-workflow-dialog>`
        : nothing;
    const content = html`<div
      data-agent-form=${this.edit || this.caseId || this.draft.restored ? nothing : 'rule.create'}
      data-agent-restored=${!this.edit && !this.caseId && this.draft.restored ? 'rule.create' : nothing}
      class="sheet"
      ?inert=${this.saving || this.settingPending}
      @setting-pending=${(e: CustomEvent<boolean>) => (this.settingPending = e.detail)}
    >
      ${this.error ? html`<div role="alert">${this.error} ${this.lostCase ? (canReviewToolRule(this.session.permissions) ? html`<a href=${ruleForToolHref(this.caseId)}>${RULE_FOR_TOOL}</a>` : nothing) : !this.dirty && (this.manager || (this.caseId && !this.source)) ? html`<sl-button size="small" @click=${() => this.start()}>Retry</sl-button>` : nothing}</div>` : nothing}
      ${this.canAcknowledge && this.receipt !== 'Proposal reviewed.' ? html`<sl-button size="small" @click=${() => this.proposal(true)}>Mark proposal reviewed</sl-button>` : nothing}
      ${this.receipt || this.loading ? nothing : this.draft.notice(() => this.startOver())}
      ${
        this.conflict
          ? ruleConflict(
              this.conflict.rule,
              { ...this.data, condition_expression: this.words },
              () => this.keepMine(),
              () => this.useSaved()
            )
          : nothing
      }
      ${this.body()}
    </div>`;
    return html`${
      sheet
        ? html`<sl-dialog
            open
            label=${this.heading}
            style=${this.full ? '--width:60rem' : ''}
            @sl-request-close=${(e: Event) => {
              if (e.target === e.currentTarget) {
                e.preventDefault();
                if (
                  !this.saving &&
                  !this.settingPending &&
                  !this.draft.isStray(e)
                )
                  this.close();
              }
            }}
          >
            <div slot="label">
              ${
                this.manager
                  ? html`<div class="steps">
                      ${this.full ? 'Review matches before saving' : 'Step ' + (this.step + 1) + ' of 4 · ' + [this.caseId ? 'Source' : 'Match', this.caseId ? 'Match' : 'Decision', 'Review', 'Verify'][this.step]}
                    </div>`
                  : nothing
              }
              ${this.heading}
            </div>
            ${content}
            <div slot="footer">${this.controls()}</div></sl-dialog
          >`
        : html`<main class="page">
            <div class="page-top">
              ${pageCrumb([{ label: 'Rules', href: '/console/rules' }], 'Rule editor')}
              <header class="page-head">
                <div>
                  <h1 tabindex="-1">Rule editor</h1>
                  ${
                    this.manager
                      ? html`<div class="page-state">
                          Review matches and calls left out before saving.
                        </div>`
                      : nothing
                  }
                </div>
                ${this.controls()}
              </header>
            </div>
            ${content}
          </main>`
    }${workflow}`;
  }
}
