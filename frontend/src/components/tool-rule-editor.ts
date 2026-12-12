import './code-rule-presets';
import {
  ruleScope,
  expressionError,
  isEveryCall,
  reviewToolRule,
  type Scope,
} from '../utils/rule-review';
import { suggestServerRules, type CodePreset } from '../api';
import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/tag/tag.js';
import './approval-workflow-dialog';
import './policy-simulator';
import type { ApprovalWorkflow } from './tool-card';
import type { AccessRule, RecentToolCall } from '../api';
import {
  DuplicateAccessRuleError,
  getMcpServerCatalogEntry,
  getRecentToolCalls,
} from '../api';
import {
  CODE_RULE_GUIDANCE,
  describeRuleSentence,
  schemaPaths,
  splitValues,
  type RuleAmount,
  type RuleHint,
  type SchemaPath,
} from '../utils/rule-words';
import { consoleDialogStyles } from '../styles/console-dialog';
import { ruleActionMeta } from '../utils/rule-actions';

/** The actions a tool rule can take, in card order, with the card's help. */
const TOOL_RULE_ACTIONS: ReadonlyArray<{
  action: 'allow' | 'deny' | 'require_approval';
  cardClass: string;
  desc: string;
}> = [
  { action: 'deny', cardClass: 'deny', desc: 'Block execution' },
  {
    action: 'require_approval',
    cardClass: 'approval',
    desc: 'Human or AI review',
  },
  { action: 'allow', cardClass: 'allow', desc: 'Execute freely' },
];

export interface RuleFormData {
  action: 'allow' | 'deny' | 'require_approval';
  condition_expression: string | null;
  condition_type: 'simple' | 'cel';
  description: string | null;
  is_enabled: boolean;
  approval_workflow_id: string | null;
}

interface SimpleCondition {
  field: string;
  operator: string;
  value: string;
}

/** Comparisons the simple builder can display as a field, operator and value. */
const SIMPLE_COMPARISON =
  /^args\.([\w.]+)\s*(==|!=|>=|<=|>|<)\s*(?:"([^"\\]*)"|'([^'\\]*)'|(-?\d+(?:\.\d+)?)|(true|false))$/;

/** Escape backslashes and quotes for a CEL double-quoted string. */
export function escapeCelString(value: string): string {
  return value.replace(/\\/g, '\\\\').replace(/"/g, '\\"');
}

/** Reverse `escapeCelString` for builder round-trips. */
export function unescapeCelString(value: string): string {
  return value.replace(/\\(["\\])/g, '$1');
}

/**
 * Translate a glob path pattern to an anchored regex.
 *
 * A double-star followed by a slash becomes a non-capturing optional
 * prefix that matches zero or more directories. A trailing double-star
 * becomes ".*". A single star becomes "[^/]*". A question mark becomes
 * "[^/]". Other regex metacharacters are escaped. The result is wrapped
 * with "(^|/)" and "$" so ".github/**" matches a path segment, not a
 * substring.
 */
export function globToAnchoredRegex(glob: string): string {
  let out = '';
  let i = 0;
  while (i < glob.length) {
    if (glob.startsWith('**', i)) {
      if (glob[i + 2] === '/') {
        out += '(?:.*/)?';
        i += 3;
      } else {
        out += '.*';
        i += 2;
      }
      continue;
    }
    const ch = glob[i];
    if (ch === '*') {
      out += '[^/]*';
    } else if (ch === '?') {
      out += '[^/]';
    } else if (/[.+^${}()|[\]\\]/.test(ch)) {
      out += '\\' + ch;
    } else {
      out += ch;
    }
    i += 1;
  }
  return `(^|/)${out}$`;
}

@customElement('tool-rule-editor')
export class ToolRuleEditor extends LitElement {
  @property({ type: Boolean }) open = false;
  @property({ type: Object }) rule: AccessRule | null = null;
  @property({ type: String }) toolName = '';
  @property({ type: Array }) workflows: ApprovalWorkflow[] = [];
  @property({ type: Object }) features: { [key: string]: boolean | string[] } =
    {};
  @property({ type: Boolean }) freeFormCode = false;
  @property({ type: Object }) toolSchema: any = null;
  /** MCP server name for an MCP tool; empty for built-in tools. */
  @property({ type: String }) serverName = '';
  /** MCP server id, used to look up known intents for this tool. */
  @property({ type: String }) serverId = '';

  @property({ type: Boolean }) globalPresets = false;
  @state() private presets: CodePreset[] = [];

  /** Known intents for this tool ("a refund"), from the server catalog. */
  @state() private _hints: RuleHint[] = [];
  /** Money arguments of this tool, in the smallest currency unit. */
  @state() private _amounts: RuleAmount[] = [];
  /** Server name a person reads ("Stripe"), from the catalog. */
  @state() private _serverLabel = '';
  @state() private _recentCalls: RecentToolCall[] = [];

  /**
   * A new rule defaults to the safe middle: ask a person. Defaulting to Deny
   * made the common case ("let me review this") two clicks and the blunt case
   * one, which is backwards for a governance tool.
   */
  @state() private _action: 'allow' | 'deny' | 'require_approval' =
    'require_approval';
  @state() private _scope: Scope = 'matching';
  @state() private _conditionExpression = '';
  @state() private _description = '';
  @state() private _isEnabled = true;
  @state() private _saving = false;
  @state() private _error: string | DuplicateAccessRuleError | null = null;

  // Simple condition builder state (OSS: single condition)
  @state() private _preservedExpression = '';
  private _originalComparison: SimpleCondition | null = null;
  @state() private _simpleField = '';
  @state() private _simpleOperator = '==';
  @state() private _simpleValue = '';

  // Advanced simple conditions (EE: multiple conditions with AND/OR)
  @state() private _conditions: SimpleCondition[] = [
    { field: '', operator: '==', value: '' },
  ];
  @state() private _conditionOperator: 'AND' | 'OR' = 'AND';
  @state() private _useCelEditor = false;

  // Approval workflow state
  @state() private _approvalWorkflowId: string | null = null;
  @state() private _approvalMode: 'human' | 'ai' = 'human';
  @state() private _showWorkflowDialog = false;
  private _initializing = false;

  private get _isEditing(): boolean {
    return this.rule !== null;
  }

  private get _hasAdvancedConditions(): boolean {
    return this.features['advanced_approvals'] === true;
  }

  static styles = [
    consoleDialogStyles,
    css`
      :host {
        display: block;
      }

      /* Ensure dialog panel is fully opaque */
      sl-dialog {
        --sl-panel-background-color: var(--sl-color-neutral-0);
        --sl-overlay-background-color: hsl(240 3.8% 46.1% / 33%);
      }

      sl-dialog::part(panel) {
        background-color: var(--sl-color-neutral-0, #fff);
        opacity: 1;
      }

      sl-dialog::part(overlay) {
        background-color: hsl(240 3.8% 46.1% / 33%);
      }

      sl-dialog::part(body) {
        background-color: var(--sl-color-neutral-0, #fff);
      }

      .form-group {
        margin-bottom: var(--sl-spacing-medium);
      }

      .form-group label {
        display: block;
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-700);
        margin-bottom: var(--sl-spacing-x-small);
      }

      .form-group .hint {
        font-size: 0.875rem;
        line-height: 1.25rem;
        color: var(--console-help-color, var(--sl-color-neutral-800));
        margin-top: var(--sl-spacing-2x-small);
      }

      sl-radio-group::part(form-control-input) {
        display: flex;
        flex-wrap: wrap;
        gap: 0.5rem 1rem;
        margin-block: 0.5rem;
      }
      .action-cards {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 9rem), 1fr));
        gap: var(--sl-spacing-small);
      }

      .action-card {
        border: 2px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        cursor: pointer;
        text-align: center;
        transition: all 0.15s ease;
        background: var(--sl-color-neutral-0);
      }

      .action-card:hover {
        border-color: var(--sl-color-neutral-400);
      }

      .action-card.selected {
        border-color: var(--sl-color-primary-600);
        background: var(--sl-color-primary-50);
      }

      .action-card.deny.selected {
        border-color: var(--sl-color-danger-600);
        background: var(--sl-color-danger-50);
      }

      /* Require approval is amber on every surface (utils/rule-actions.ts). */
      .action-card.approval.selected {
        border-color: var(--sl-color-warning-600);
        background: var(--sl-color-warning-50);
      }

      .action-card.allow.selected {
        border-color: var(--sl-color-success-600);
        background: var(--sl-color-success-50);
      }

      .action-card .action-icon {
        font-size: 1.5rem;
        margin-bottom: var(--sl-spacing-x-small);
      }

      .action-card .action-label {
        font-weight: var(--sl-font-weight-semibold);
        font-size: var(--sl-font-size-small);
      }

      .action-card .action-desc {
        font-size: 0.875rem;
        line-height: 1.25rem;
        color: var(--console-help-color, var(--sl-color-neutral-800));
        margin-top: var(--sl-spacing-2x-small);
      }

      .condition-section {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
      }

      .suggestions,
      .hint-choices {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-2x-small);
      }

      .hint-choices {
        margin: var(--sl-spacing-x-small) 0;
      }

      .suggestion {
        font: inherit;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-link-color, var(--sl-color-primary-600));
        background: none;
        border: none;
        padding: 0;
        cursor: pointer;
        text-decoration: underline;
        text-underline-offset: 2px;
      }

      .simple-condition > .wide {
        grid-column: 1 / -1;
      }

      .value-chips {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .inner-path {
        margin-top: var(--sl-spacing-2x-small);
      }

      .rule-sentence {
        margin: var(--sl-spacing-small) 0 0;
        font-size: var(--console-text-body, 14px);
        line-height: 1.5;
        color: var(--sl-color-neutral-900);
      }

      @media (max-width: 600px) {
        .condition-section .simple-condition {
          grid-template-columns: 1fr;
        }
      }

      .simple-condition {
        display: grid;
        grid-template-columns: minmax(140px, 3fr) minmax(100px, 2fr) minmax(
            80px,
            2fr
          );
        gap: var(--sl-spacing-small);
        align-items: start;
      }

      /* Make parameter select dropdown wider than the trigger */
      .param-select::part(listbox) {
        min-width: 220px;
      }

      /* Multi-condition row with delete button */
      .condition-row {
        display: flex;
        align-items: end;
        gap: var(--sl-spacing-x-small);
      }

      .condition-row .simple-condition {
        flex: 1;
      }

      .condition-row sl-icon-button {
        margin-bottom: 4px;
      }

      .condition-join {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin: var(--sl-spacing-x-small) 0;
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }

      .condition-join .join-line {
        flex: 1;
        height: 1px;
        background: var(--sl-color-neutral-300);
      }

      .join-toggle {
        cursor: pointer;
        padding: 2px 8px;
        border: 0;
        border-radius: var(--sl-border-radius-pill);
        background: var(--sl-color-neutral-200);
        color: inherit;
        font: inherit;
        font-weight: var(--sl-font-weight-semibold);
        user-select: none;
        transition: background 0.1s ease;
      }

      .join-toggle:hover {
        background: var(--sl-color-neutral-300);
      }

      .join-toggle:focus-visible,
      .action-card:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }

      .condition-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }

      .cel-toggle {
        margin-left: auto;
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }

      .dialog-footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }

      .cel-help {
        margin-top: var(--sl-spacing-small);
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }

      .cel-help code {
        background: var(--sl-color-neutral-100);
        padding: 0.1em 0.3em;
        border-radius: 3px;
        font-size: 0.9em;
      }

      .args-list {
        margin-top: var(--sl-spacing-x-small);
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
      }

      /* Approval workflow section */
      .approval-section {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
      }

      .approval-mode-cards {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      .approval-mode-card {
        border: 2px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        cursor: pointer;
        text-align: center;
        transition: all 0.15s ease;
        background: var(--sl-color-neutral-0);
      }

      .approval-mode-card:hover {
        border-color: var(--sl-color-neutral-400);
      }

      .approval-mode-card.selected {
        border-color: var(--sl-color-primary-600);
        background: var(--sl-color-primary-50);
      }

      .approval-mode-card .mode-icon {
        font-size: 1.2rem;
        margin-bottom: 2px;
      }

      .approval-mode-card .mode-label {
        font-weight: var(--sl-font-weight-semibold);
        font-size: var(--sl-font-size-small);
      }

      .workflow-select-row {
        display: flex;
        align-items: end;
        gap: var(--sl-spacing-small);
      }

      .workflow-select-row sl-select {
        flex: 1;
      }
    `,
  ];

  updated(changedProperties: Map<string, any>) {
    if (changedProperties.has('open') && this.open) {
      this.presets = [];
      if (
        this.globalPresets &&
        this.freeFormCode &&
        !this.rule &&
        this.serverId
      ) {
        const tool = this.toolName;
        const server = this.serverId;
        void suggestServerRules(server, { codeTool: tool })
          .then((data) => {
            if (
              this.open &&
              this.toolName === tool &&
              this.serverId === server &&
              !this.rule
            ) {
              this.presets = data.code_presets ?? [];
            }
          })
          .catch(() => {});
      }
      this._initForm();
      void this._loadContext();
    }
  }

  /** Known intents and recent real calls for this tool. Both are optional. */
  private async _loadContext() {
    const tool = this.toolName;
    const [entry, calls] = await Promise.all([
      this.serverId
        ? getMcpServerCatalogEntry(this.serverId).catch(() => null)
        : Promise.resolve(null),
      tool ? getRecentToolCalls(tool).catch(() => []) : Promise.resolve([]),
    ]);
    if (tool !== this.toolName) return;
    this._hints = (entry?.hints || []).filter((h) => h.tool === tool);
    this._amounts = (entry?.amounts || []).filter((a) => a.tool === tool);
    this._serverLabel = entry?.name || this.serverName || '';
    this._recentCalls = calls;
  }

  /** Fill the condition with a known intent, such as "a refund". */
  private _applyHint(hint: RuleHint) {
    const condition = hint.values
      ? {
          field: hint.argument,
          operator: 'in',
          value: hint.values.map(String).join(', '),
        }
      : { field: hint.argument, operator: '==', value: String(hint.equals) };
    if (this._hasAdvancedConditions) {
      this._useCelEditor = false;
      this._conditions = [condition];
      this._conditionOperator = 'AND';
    } else {
      this._simpleField = condition.field;
      this._simpleOperator = condition.operator;
      this._simpleValue = condition.value;
    }
    if (!this._description.trim()) {
      const label = hint.label.replace(/^an? /, '');
      this._description = label.charAt(0).toUpperCase() + label.slice(1);
    }
  }

  private _initForm() {
    this._initializing = true;
    const saved = this.rule?.condition_expression?.trim();
    this._scope =
      this.rule && (!saved || isEveryCall(saved)) ? 'every' : 'matching';
    this._simpleField = '';
    this._simpleOperator = '==';
    this._simpleValue = '';
    this._preservedExpression = '';
    this._originalComparison = null;
    if (this.rule) {
      this._action = this.rule.action as 'allow' | 'deny' | 'require_approval';
      this._conditionExpression = this.rule.condition_expression || '';
      this._description = this.rule.description || '';
      this._isEnabled = this.rule.is_enabled;

      // Approval workflow
      this._approvalWorkflowId = this.rule.approval_workflow_id || null;
      if (this._approvalWorkflowId) {
        const workflow = this.workflows.find(
          (p) => p.id === this._approvalWorkflowId
        );
        this._approvalMode =
          workflow?.approval_type === 'ai_driven' ? 'ai' : 'human';
      } else {
        this._approvalMode = 'human';
      }

      // Try to parse existing CEL expression into simple conditions
      if (this._hasAdvancedConditions && this._conditionExpression) {
        const parsed = this._parseCelExpression(this._conditionExpression);
        if (parsed) {
          this._conditions = parsed.conditions;
          this._conditionOperator = parsed.operator;
          this._useCelEditor = false;
        } else {
          // Expression is too complex for simple editor, fall back to CEL
          this._conditions = [{ field: '', operator: '==', value: '' }];
          this._conditionOperator = 'AND';
          this._useCelEditor = true;
        }
      } else if (!this._hasAdvancedConditions && this._conditionExpression) {
        // OSS mode: try to parse single condition
        const parsed = this._parseSingleCondition(this._conditionExpression);
        if (parsed) {
          if (SIMPLE_COMPARISON.test(this._conditionExpression.trim()))
            this._originalComparison = parsed;
          this._simpleField = parsed.field;
          this._simpleOperator = parsed.operator;
          this._simpleValue = parsed.value;
        }
        if (
          this._buildSimpleExpression().trim() !==
          this._conditionExpression.trim()
        ) {
          this._preservedExpression = this._conditionExpression;
          this._simpleField = '';
          this._simpleValue = '';
        }
        this._useCelEditor = false;
      } else {
        this._conditions = [{ field: '', operator: '==', value: '' }];
        this._conditionOperator = 'AND';
        this._useCelEditor = false;
      }
    } else {
      this._action = 'require_approval';
      this._conditionExpression = '';
      this._description = '';
      this._isEnabled = true;
      this._conditions = [{ field: '', operator: '==', value: '' }];
      this._conditionOperator = 'AND';
      this._useCelEditor = false;
      // A new approval rule starts on the account's default workflow, so
      // the rule reads and works without a second decision.
      this._approvalWorkflowId =
        this.workflows.find(
          (w) => w.is_default && w.approval_type !== 'ai_driven'
        )?.id || null;
      this._approvalMode = 'human';
    }
    this._showWorkflowDialog = false;
    this._error = null;
    this._saving = false;
    // Clear the guard after Shoelace has processed slotted options
    this.updateComplete.then(() => {
      this._initializing = false;
    });
  }

  /**
   * Parse a single CEL condition like `args.field == "value"` or `args.field > 100`
   */
  private _parseSingleCondition(expr: string): SimpleCondition | null {
    // Match: args.FIELD OP VALUE
    const inMatch = expr.trim().match(/^args\.([\w.]+)\s+in\s+\[(.*)\]$/);
    if (inMatch) {
      const values = Array.from(
        inMatch[2].matchAll(/"((?:\\.|[^"\\])*)"|'([^']*)'|(-?\d+(?:\.\d+)?)/g)
      ).map((m) =>
        m[1] !== undefined ? unescapeCelString(m[1]) : (m[2] ?? m[3])
      );
      if (values.length > 0) {
        return { field: inMatch[1], operator: 'in', value: values.join(', ') };
      }
    }

    const match = expr.trim().match(SIMPLE_COMPARISON);
    if (match) {
      return {
        field: match[1],
        operator: match[2],
        value: match[3] ?? match[4] ?? match[5] ?? match[6],
      };
    }

    // Match: args.FIELD.contains("value")
    const containsMatch = expr
      .trim()
      .match(/^args\.([\w.]+)\.contains\("([^"]*)"\)$/);
    if (containsMatch) {
      return {
        field: containsMatch[1],
        operator: 'contains',
        value: containsMatch[2],
      };
    }

    // Match: args.FIELD.startsWith("value")
    const startsMatch = expr
      .trim()
      .match(/^args\.([\w.]+)\.startsWith\("([^"]*)"\)$/);
    if (startsMatch) {
      return {
        field: startsMatch[1],
        operator: 'starts_with',
        value: startsMatch[2],
      };
    }

    // Match: args.FIELD.endsWith("value")
    const endsMatch = expr
      .trim()
      .match(/^args\.([\w.]+)\.endsWith\("([^"]*)"\)$/);
    if (endsMatch) {
      return {
        field: endsMatch[1],
        operator: 'ends_with',
        value: endsMatch[2],
      };
    }

    // Match: args.FIELD.matches("...") (glob rows reopen as regex)
    const matchesMatch = expr
      .trim()
      .match(/^args\.([\w.]+)\.matches\("((?:\\.|[^"\\])*)"\)$/);
    if (matchesMatch) {
      return {
        field: matchesMatch[1],
        operator: 'matches',
        value: unescapeCelString(matchesMatch[2]),
      };
    }

    return null;
  }

  /**
   * Parse a CEL expression into multiple simple conditions joined by && or ||
   */
  private _parseCelExpression(
    expr: string
  ): { conditions: SimpleCondition[]; operator: 'AND' | 'OR' } | null {
    // Try splitting by && first, then ||
    for (const [separator, op] of [
      [' && ', 'AND'],
      [' || ', 'OR'],
    ] as const) {
      const parts = expr.split(separator);
      const conditions: SimpleCondition[] = [];
      let allParsed = true;

      for (const part of parts) {
        const parsed = this._parseSingleCondition(part.trim());
        if (parsed) {
          conditions.push(parsed);
        } else {
          allParsed = false;
          break;
        }
      }

      if (allParsed && conditions.length > 0) {
        return { conditions, operator: op };
      }
    }

    // Single condition (no separator)
    const single = this._parseSingleCondition(expr.trim());
    if (single) {
      return { conditions: [single], operator: 'AND' };
    }

    return null;
  }

  private _getToolArguments(): string[] {
    if (!this.toolSchema?.properties) return [];
    return Object.keys(this.toolSchema.properties);
  }

  private _schemaPaths(): SchemaPath[] {
    return schemaPaths(this.toolSchema);
  }

  /** The schema path a field is, or sits inside (a free-form object). */
  private _pathFor(field: string): SchemaPath | undefined {
    const paths = this._schemaPaths();
    return (
      paths.find((p) => p.path === field) ||
      paths.find((p) => p.freeForm && field.startsWith(`${p.path}.`))
    );
  }

  private _buildSimpleExpression(): string {
    if (this._preservedExpression) return this._preservedExpression;
    const original = this._originalComparison;
    if (
      original &&
      original.field === this._simpleField &&
      original.operator === this._simpleOperator &&
      original.value === this._simpleValue
    ) {
      return this._conditionExpression;
    }
    if (!this._simpleField || !this._simpleValue) {
      return this.rule?.condition_expression?.trim() === 'true' ? 'true' : '';
    }
    return this._buildConditionExpression(
      this._simpleField,
      this._simpleOperator,
      this._simpleValue
    );
  }

  private _buildConditionExpression(
    field: string,
    operator: string,
    value: string
  ): string {
    if (!field || !value) return '';

    const fieldRef = `args.${field}`;
    const numVal = Number(value);
    const isNumber = !isNaN(numVal) && value.trim() !== '';
    const isBoolean =
      (value.trim() === 'true' || value.trim() === 'false') &&
      this._pathFor(field)?.type === 'boolean';

    if (isBoolean && (operator === '==' || operator === '!=')) {
      return `${fieldRef} ${operator} ${value.trim()}`;
    }

    switch (operator) {
      case 'in': {
        const values = splitValues(value);
        if (values.length === 0) return '';
        const type = this._pathFor(field)?.type;
        const literal = (v: string) =>
          type === 'boolean' && (v === 'true' || v === 'false')
            ? v
            : !isNaN(Number(v)) && type !== 'string'
              ? v
              : `"${escapeCelString(v)}"`;
        return `${fieldRef} in [${values.map(literal).join(', ')}]`;
      }
      case '==':
        return isNumber
          ? `${fieldRef} == ${numVal}`
          : `${fieldRef} == "${value}"`;
      case '!=':
        return isNumber
          ? `${fieldRef} != ${numVal}`
          : `${fieldRef} != "${value}"`;
      case '>':
        return `${fieldRef} > ${isNumber ? numVal : `"${value}"`}`;
      case '>=':
        return `${fieldRef} >= ${isNumber ? numVal : `"${value}"`}`;
      case '<':
        return `${fieldRef} < ${isNumber ? numVal : `"${value}"`}`;
      case '<=':
        return `${fieldRef} <= ${isNumber ? numVal : `"${value}"`}`;
      case 'contains':
        return `${fieldRef}.contains("${value}")`;
      case 'starts_with':
        return `${fieldRef}.startsWith("${value}")`;
      case 'ends_with':
        return `${fieldRef}.endsWith("${value}")`;
      case 'matches':
        return `${fieldRef}.matches("${escapeCelString(value)}")`;
      case 'glob':
        return `${fieldRef}.matches("${escapeCelString(globToAnchoredRegex(value))}")`;
      default:
        return `${fieldRef} ${operator} "${value}"`;
    }
  }

  private _activeOperators(): string[] {
    if (this._useCelEditor) {
      return [];
    }
    if (this._hasAdvancedConditions) {
      return this._conditions.map((c) => c.operator);
    }
    return [this._simpleOperator];
  }

  private _usesGlobOperator(): boolean {
    return this._activeOperators().some((op) => op === 'glob');
  }

  /**
   * Keep the glob text in description when the user leaves it empty so
   * the saved row still reads as written after the pattern is stored as
   * an anchored regex. Each pattern is a short sentence so a deny
   * reason is not the raw glob.
   */
  private _globDescriptionFallback(): string | null {
    if (this._hasAdvancedConditions && !this._useCelEditor) {
      const globs = this._conditions
        .filter((c) => c.operator === 'glob' && c.field && c.value)
        .map((c) => `Path pattern: ${c.value}`);
      return globs.length ? globs.join(', ') : null;
    }
    if (
      !this._hasAdvancedConditions &&
      this._simpleOperator === 'glob' &&
      this._simpleField &&
      this._simpleValue
    ) {
      return `Path pattern: ${this._simpleValue}`;
    }
    return null;
  }

  private _buildMultiConditionExpression(): string {
    const parts = this._conditions
      .map((c) => this._buildConditionExpression(c.field, c.operator, c.value))
      .filter((p) => p.length > 0);
    if (parts.length === 0) return '';
    if (parts.length === 1) return parts[0];
    const joiner = this._conditionOperator === 'AND' ? ' && ' : ' || ';
    return parts.join(joiner);
  }

  private _addCondition() {
    this._conditions = [
      ...this._conditions,
      { field: '', operator: '==', value: '' },
    ];
  }

  private _removeCondition(index: number) {
    if (this._conditions.length <= 1) return;
    this._conditions = this._conditions.filter((_, i) => i !== index);
  }

  private _updateCondition(
    index: number,
    key: keyof SimpleCondition,
    value: string
  ) {
    this._conditions = this._conditions.map((c, i) =>
      i === index ? { ...c, [key]: value } : c
    );
  }

  /**
   * Deny / Require approval / Allow as a radio group styled as cards.
   *
   * One tab stop on the chosen card (roving tabindex); arrow keys move and
   * choose, as in any radio group, and Enter or Space chooses the focused
   * card. Labels, icons and colours come from utils/rule-actions.ts.
   */
  private _renderActionCards() {
    return html`
      <div
        class="action-cards"
        role="radiogroup"
        aria-labelledby="rule-action-label"
        @keydown=${this._handleActionKeydown}
      >
        ${TOOL_RULE_ACTIONS.map(({ action, cardClass, desc }) => {
          const meta = ruleActionMeta(action);
          const selected = this._action === action;
          return html`
            <div
              class="action-card ${cardClass} ${selected ? 'selected' : ''}"
              role="radio"
              aria-checked=${selected ? 'true' : 'false'}
              tabindex=${selected ? 0 : -1}
              data-action=${action}
              @click=${() => (this._action = action)}
            >
              <div class="action-icon">
                <sl-icon
                  name=${meta.icon}
                  aria-hidden="true"
                  style="font-size: 1.5rem; color: var(--sl-color-${meta.variant}-600);"
                ></sl-icon>
              </div>
              <div class="action-label">${meta.label}</div>
              <div class="action-desc">${desc}</div>
            </div>
          `;
        })}
      </div>
    `;
  }

  private _handleActionKeydown = (event: KeyboardEvent) => {
    const actions = TOOL_RULE_ACTIONS.map((entry) => entry.action);
    const current = actions.indexOf(this._action);
    let next = current;
    switch (event.key) {
      case 'ArrowRight':
      case 'ArrowDown':
        next = (current + 1) % actions.length;
        break;
      case 'ArrowLeft':
      case 'ArrowUp':
        next = (current - 1 + actions.length) % actions.length;
        break;
      case 'Home':
        next = 0;
        break;
      case 'End':
        next = actions.length - 1;
        break;
      case 'Enter':
      case ' ': {
        const card = (event.target as HTMLElement | null)?.closest?.(
          '.action-card'
        ) as HTMLElement | null;
        const action = card?.dataset.action as RuleFormData['action'];
        if (action) {
          event.preventDefault();
          this._action = action;
        }
        return;
      }
      default:
        return;
    }
    event.preventDefault();
    this._action = actions[next];
    void this.updateComplete.then(() => {
      this.renderRoot
        .querySelector<HTMLElement>(
          `.action-card[data-action="${actions[next]}"]`
        )
        ?.focus();
    });
  };

  private _toggleJoinOperator() {
    this._conditionOperator = this._conditionOperator === 'AND' ? 'OR' : 'AND';
  }

  private _invalidPatternMessage(): string | null {
    const rows: SimpleCondition[] =
      this._hasAdvancedConditions && !this._useCelEditor
        ? this._conditions
        : [
            {
              field: this._simpleField,
              operator: this._simpleOperator,
              value: this._simpleValue,
            },
          ];
    for (const row of rows) {
      if (!row.field || !row.value) {
        continue;
      }
      if (row.operator === 'matches') {
        try {
          new RegExp(row.value);
        } catch {
          return 'That regex does not compile.';
        }
      }
      if (row.operator === 'glob') {
        try {
          new RegExp(globToAnchoredRegex(row.value));
        } catch {
          return 'That path pattern does not compile.';
        }
      }
    }
    return null;
  }

  private _conditionFields(): Pick<
    RuleFormData,
    'condition_expression' | 'condition_type'
  > {
    if (this._scope === 'every')
      return {
        condition_expression:
          this.rule?.condition_expression &&
          isEveryCall(this.rule.condition_expression)
            ? this.rule.condition_expression
            : null,
        condition_type:
          this.rule?.condition_expression &&
          isEveryCall(this.rule.condition_expression)
            ? this.rule.condition_type
            : 'simple',
      };
    const expression =
      (this._hasAdvancedConditions
        ? this._useCelEditor
          ? this._conditionExpression.trim()
          : this._buildMultiConditionExpression()
        : this._buildSimpleExpression()) || null;
    return {
      condition_expression: expression,
      condition_type:
        this.rule && expression === this.rule.condition_expression
          ? this.rule.condition_type
          : expression
            ? 'cel'
            : 'simple',
    };
  }

  private _draftForTest(): Record<string, unknown> {
    return {
      action: this._action,
      ...this._conditionFields(),
      description: this._description,
      is_enabled: this._isEnabled,
    };
  }

  private _scopeError() {
    if (this._scope === 'every') return '';
    if (
      this._hasAdvancedConditions &&
      !this._useCelEditor &&
      this._conditions.some((c) => !c.field.trim() || !c.value)
    )
      return 'Complete each comparison or choose Every call.';
    return expressionError(this._conditionFields().condition_expression || '');
  }

  private _handleSave() {
    if (this._saving) return;
    const patternError =
      this._scopeError() ||
      (this._scope === 'matching' && this._invalidPatternMessage());
    if (patternError) {
      this._error = patternError;
      return;
    }

    // Read the workflow select value directly from the DOM as a safety net
    // in case sl-change events were suppressed during initialization.
    let approvalWorkflowId: string | null = this._approvalWorkflowId;
    if (this._action === 'require_approval') {
      const workflowSelect = this.shadowRoot?.querySelector(
        '.workflow-select-row sl-select'
      ) as any;
      if (workflowSelect) {
        approvalWorkflowId = workflowSelect.value || null;
      }
    } else {
      approvalWorkflowId = null;
    }

    const formData: RuleFormData = {
      action: this._action,
      ...this._conditionFields(),
      description:
        this._description.trim() ||
        (this._scope === 'every' ? null : this._globDescriptionFallback()),
      is_enabled: this._isEnabled,
      approval_workflow_id: approvalWorkflowId,
    };

    this._saving = true;
    this._error = null;
    let settled = false;
    const resolve = () => {
      if (settled) return;
      settled = true;
      this._saving = false;
      this._handleClose();
    };
    const reject = (message: string | DuplicateAccessRuleError) => {
      if (settled) return;
      settled = true;
      this._saving = false;
      this._error = message;
    };
    this.dispatchEvent(
      new CustomEvent('save-rule', {
        detail: {
          rule: this.rule,
          formData,
          resolve,
          reject,
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleClose(e?: Event) {
    if (this._saving) {
      e?.preventDefault();
      return;
    }
    this.dispatchEvent(
      new CustomEvent('close', { bubbles: true, composed: true })
    );
  }

  private _renderOperatorSelect(
    value: string,
    onChange: (val: string) => void
  ) {
    return html`
      <sl-select
        aria-label="Comparison operator"
        size="small"
        value=${value}
        @sl-change=${(e: Event) => onChange((e.target as any).value)}
      >
        <sl-option value="==">equals</sl-option>
        <sl-option value="in">is one of</sl-option>
        <sl-option value="!=">not equals</sl-option>
        <sl-option value=">">greater than</sl-option>
        <sl-option value=">=">greater or equal</sl-option>
        <sl-option value="<">less than</sl-option>
        <sl-option value="<=">less or equal</sl-option>
        <sl-option value="contains">contains</sl-option>
        <sl-option value="starts_with">starts with</sl-option>
        <sl-option value="ends_with">ends with</sl-option>
        <sl-option value="matches">matches regex</sl-option>
        <sl-option value="glob">matches path pattern</sl-option>
      </sl-select>
    `;
  }

  private _renderMatcherHints() {
    const globNote = this._usesGlobOperator()
      ? html`<div class="hint">
          Path patterns are stored as an anchored regex. Reopening a rule shows
          them as matches regex.
        </div>`
      : '';
    return html`${globNote}`;
  }

  /**
   * Pick an argument from the tool's input schema, nested paths included.
   * A free-form object (such as `parameters`) takes a key typed below it.
   */
  private _renderFieldInput(value: string, onChange: (val: string) => void) {
    const paths = this._schemaPaths();
    if (paths.length > 0) {
      const base = this._pathFor(value);
      const selected = base?.path ?? value;
      const inside =
        base?.freeForm && value.startsWith(`${base.path}.`)
          ? value.slice(base.path.length + 1)
          : '';
      return html`
        <sl-select
          aria-label="Condition argument"
          class="param-select"
          size="small"
          hoist
          value=${selected}
          @sl-change=${(e: Event) => onChange((e.target as any).value)}
          placeholder="Pick an argument"
        >
          ${paths.map(
            (p) =>
              html`<sl-option value=${p.path} title=${p.description || ''}
                >${p.path}</sl-option
              >`
          )}
        </sl-select>
        ${
          base?.freeForm
            ? html`<sl-input
                aria-label=${`Key inside ${base.path}`}
                class="inner-path"
                size="small"
                .value=${inside}
                placeholder=${`key inside ${base.path}, e.g. amount`}
                @sl-input=${(e: Event) => {
                  const key = ((e.target as any).value || '').trim();
                  onChange(key ? `${base.path}.${key}` : base.path);
                }}
              ></sl-input>`
            : ''
        }
      `;
    }
    return html`
      <sl-input
        aria-label="Condition argument"
        size="small"
        value=${value}
        @sl-input=${(e: Event) => onChange((e.target as any).value)}
        placeholder="e.g., command"
      ></sl-input>
    `;
  }

  /**
   * A value field. "is one of" keeps each value as a removable chip that
   * wraps; schema examples show only while the field is empty.
   */
  private _renderValueInput(
    field: string,
    operator: string,
    value: string,
    onChange: (val: string) => void
  ) {
    const suggestions = this._pathFor(field)?.suggestions || [];
    const values = splitValues(value);
    const add = (raw: string) => {
      const extra = splitValues(raw).filter((v) => !values.includes(v));
      if (extra.length) onChange([...values, ...extra].join(', '));
    };
    const examples =
      suggestions.length && !value.trim()
        ? html`<div class="suggestions" data-testid="value-suggestions">
            <span class="hint">Examples:</span>
            ${suggestions.map(
              (sug) =>
                html`<button
                  type="button"
                  class="suggestion"
                  @click=${() => (operator === 'in' ? add(sug) : onChange(sug))}
                >
                  ${sug}
                </button>`
            )}
          </div>`
        : '';
    if (operator !== 'in') {
      return html`<sl-input
          aria-label="Condition value"
          size="small"
          .value=${value}
          @sl-input=${(e: Event) => onChange((e.target as any).value)}
          placeholder="e.g., production"
        ></sl-input>
        ${examples}`;
    }
    return html`
      <div class="value-chips" data-testid="value-chips">
        ${values.map(
          (v) =>
            html`<sl-tag
              size="small"
              removable
              @sl-remove=${() =>
                onChange(values.filter((x) => x !== v).join(', '))}
              >${v}</sl-tag
            >`
        )}
      </div>
      <sl-input
        aria-label="Add a value"
        size="small"
        placeholder="add a value, then Enter"
        @keydown=${(e: KeyboardEvent) => {
          const input = e.target as any;
          if (e.key === 'Enter' || e.key === ',') {
            e.preventDefault();
            add(input.value);
            input.value = '';
          }
        }}
        @sl-change=${(e: Event) => {
          const input = e.target as any;
          add(input.value);
          input.value = '';
        }}
      ></sl-input>
      ${examples}
    `;
  }

  /** One-click conditions for known intents of this tool ("Refunds"). */
  private _renderHintChoices() {
    if (this._hints.length === 0) return '';
    return html`
      <div class="hint-choices" data-testid="rule-hints">
        <span class="hint">Common choices:</span>
        ${this._hints.map(
          (hint) =>
            html`<sl-button
              size="small"
              pill
              @click=${() => this._applyHint(hint)}
              >${hint.label.replace(/^an? /, '')}</sl-button
            >`
        )}
      </div>
    `;
  }

  /** The rule in plain words, updated as it is built. */
  private _renderSentence() {
    const workflow = this.workflows.find(
      (w) => w.id === this._approvalWorkflowId
    );
    const conditions = this._hasAdvancedConditions
      ? this._conditions
      : [
          {
            field: this._simpleField,
            operator: this._simpleOperator,
            value: this._simpleValue,
          },
        ];
    if (this._scopeError())
      return html`<p class="hint" role="status">${this._scopeError()}</p>`;
    const sentence = describeRuleSentence({
      serverLabel: this._serverLabel,
      toolName: this.toolName,
      action: this._action,
      workflowName:
        this._action === 'require_approval' ? workflow?.name || null : null,
      conditions,
      joiner: this._conditionOperator,
      hints: this._hints,
      amounts: this._amounts,
      celExpression:
        this._hasAdvancedConditions && this._useCelEditor
          ? this._conditionExpression
          : this._preservedExpression || undefined,
    });
    return html`<p class="rule-sentence" data-testid="rule-sentence">
        ${sentence}
      </p>
      <p class="hint">Other calls to this tool: unchanged.</p>`;
  }

  private _renderConditionEditor() {
    if (!this._hasAdvancedConditions) {
      // Simple mode (OSS): single condition
      return html`
        <div class="condition-section">
          <div class="simple-condition">
            <div>
              <label>Parameter</label>
              ${this._renderFieldInput(
                this._simpleField,
                (v) => (this._simpleField = v)
              )}
            </div>
            <div>
              <label>Operator</label>
              ${this._renderOperatorSelect(
                this._simpleOperator,
                (v) => (this._simpleOperator = v)
              )}
            </div>
            <div class=${this._simpleOperator === 'in' ? 'wide' : ''}>
              <label>Value</label>
              ${this._renderValueInput(
                this._simpleField,
                this._simpleOperator,
                this._simpleValue,
                (v) => (this._simpleValue = v)
              )}
            </div>
          </div>
          ${
            this._simpleField && this._simpleValue
              ? html`<div
                  class="cel-help"
                  style="margin-top: var(--sl-spacing-small);"
                >
                  Exact rule: <code>${this._buildSimpleExpression()}</code>
                </div>`
              : ''
          }
          ${this._renderMatcherHints()}
        </div>
      `;
    }

    // Advanced mode (EE)
    if (this._useCelEditor) {
      return this._renderCelEditor();
    }

    return this._renderMultiConditionEditor();
  }

  private _renderMultiConditionEditor() {
    const builtExpr = this._buildMultiConditionExpression();

    return html`
      <div class="condition-section">
        ${this._conditions.map((cond, i) => {
          const isLast = i === this._conditions.length - 1;
          return html`
            <div class="condition-row">
              <div class="simple-condition">
                <div>
                  ${i === 0 ? html`<label>Parameter</label>` : ''}
                  ${this._renderFieldInput(cond.field, (v) =>
                    this._updateCondition(i, 'field', v)
                  )}
                </div>
                <div>
                  ${i === 0 ? html`<label>Operator</label>` : ''}
                  ${this._renderOperatorSelect(cond.operator, (v) =>
                    this._updateCondition(i, 'operator', v)
                  )}
                </div>
                <div class=${cond.operator === 'in' ? 'wide' : ''}>
                  ${i === 0 ? html`<label>Value</label>` : ''}
                  ${this._renderValueInput(
                    cond.field,
                    cond.operator,
                    cond.value,
                    (v) => this._updateCondition(i, 'value', v)
                  )}
                </div>
              </div>
              ${
                this._conditions.length > 1
                  ? html`<sl-icon-button
                      name="x-lg"
                      label="Remove condition"
                      style="font-size: 0.75rem;"
                      @click=${() => this._removeCondition(i)}
                    ></sl-icon-button>`
                  : ''
              }
            </div>
            ${
              !isLast
                ? html`
                    <div class="condition-join">
                      <span class="join-line"></span>
                      <button
                        type="button"
                        class="join-toggle"
                        aria-label=${`Conditions joined with ${this._conditionOperator}. Switch to ${
                          this._conditionOperator === 'AND' ? 'OR' : 'AND'
                        }`}
                        @click=${() => this._toggleJoinOperator()}
                      >
                        ${this._conditionOperator}
                      </button>
                      <span class="join-line"></span>
                    </div>
                  `
                : ''
            }
          `;
        })}

        <div class="condition-actions">
          <sl-button
            size="small"
            variant="text"
            @click=${() => this._addCondition()}
          >
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            Add condition
          </sl-button>
          <span class="cel-toggle">
            <sl-switch
              size="small"
              ?checked=${this._useCelEditor}
              @sl-change=${(e: Event) => {
                const checked = (e.target as any).checked;
                if (checked) {
                  // Pre-populate CEL editor with the built expression
                  this._conditionExpression = builtExpr;
                }
                this._useCelEditor = checked;
              }}
            >
              Advanced (CEL)
            </sl-switch>
          </span>
        </div>

        ${
          builtExpr
            ? html`<div
                class="cel-help"
                style="margin-top: var(--sl-spacing-small);"
              >
                Exact rule: <code>${builtExpr}</code>
              </div>`
            : ''
        }
        ${this._renderMatcherHints()}
      </div>
    `;
  }

  private _renderCelEditor() {
    const args = this._getToolArguments();

    return html`
      <div class="condition-section">
        <sl-textarea
          label="CEL expression (advanced)"
          size="small"
          rows="3"
          value=${this._conditionExpression}
          @sl-input=${(e: Event) =>
            (this._conditionExpression = (e.target as any).value)}
          placeholder='e.g., args.amount > 1000 && args.currency == "USD"'
          help-text="Enter a condition for matching calls."
        ></sl-textarea>
        <div class="cel-help">
          <strong>Available variables:</strong> <code>args.*</code> (tool
          arguments), <code>tool_name</code>, <code>user_id</code><br />
          <strong>Examples:</strong>
          <code>args.command.contains("rm")</code>,
          <code>args.amount > 100</code>,
          <code>args.env == "production"</code>
        </div>
        ${
          args.length > 0
            ? html`
                <div class="args-list">
                  <strong
                    style="font-size: var(--sl-font-size-x-small); color: var(--sl-color-neutral-600);"
                    >Tool parameters:</strong
                  >
                  ${args.map(
                    (arg) =>
                      html`<sl-badge variant="neutral" pill>${arg}</sl-badge>`
                  )}
                </div>
              `
            : ''
        }

        <div class="condition-actions">
          <span class="cel-toggle">
            <sl-switch
              size="small"
              ?checked=${this._useCelEditor}
              @sl-change=${() => (this._useCelEditor = false)}
            >
              Advanced (CEL)
            </sl-switch>
          </span>
        </div>
      </div>
    `;
  }

  private _renderApprovalSection() {
    const hasAdvanced = this._hasAdvancedConditions;
    const humanWorkflows = this.workflows.filter(
      (p) => p.approval_type !== 'ai_driven'
    );
    const aiWorkflows = this.workflows.filter(
      (p) => p.approval_type === 'ai_driven'
    );

    return html`
      <div class="form-group">
        <label>Approval Configuration</label>
        <div class="approval-section">
          ${
            hasAdvanced
              ? html`
                  <div class="approval-mode-cards">
                    <div
                      class="approval-mode-card ${
                        this._approvalMode === 'human' ? 'selected' : ''
                      }"
                      @click=${() => {
                        this._approvalMode = 'human';
                        this._approvalWorkflowId = null;
                      }}
                    >
                      <div class="mode-icon">
                        <sl-icon name="person-check"></sl-icon>
                      </div>
                      <div class="mode-label">Human Approval</div>
                    </div>
                    <div
                      class="approval-mode-card ${
                        this._approvalMode === 'ai' ? 'selected' : ''
                      }"
                      @click=${() => {
                        this._approvalMode = 'ai';
                        this._approvalWorkflowId = null;
                      }}
                    >
                      <div class="mode-icon">
                        <sl-icon name="robot"></sl-icon>
                      </div>
                      <div class="mode-label">AI Approval</div>
                    </div>
                  </div>
                `
              : ''
          }

          <div class="workflow-select-row">
            <sl-select
              aria-label="Approval workflow"
              size="small"
              hoist
              placeholder="Select an approval workflow..."
              .value=${this._approvalWorkflowId || ''}
              clearable
              @sl-change=${(e: Event) => {
                if (this._initializing) return;
                const val = (e.target as any).value;
                this._approvalWorkflowId = val || null;
              }}
              @sl-clear=${() => {
                this._approvalWorkflowId = null;
              }}
            >
              ${
                this._approvalMode === 'ai'
                  ? html`
                      ${
                        aiWorkflows.length === 0
                          ? html`<sl-option disabled value=""
                              >No AI workflows - create one below</sl-option
                            >`
                          : aiWorkflows.map(
                              (p) =>
                                html`<sl-option value=${p.id}
                                  >${p.name}</sl-option
                                >`
                            )
                      }
                    `
                  : html`
                      ${
                        humanWorkflows.length === 0
                          ? html`<sl-option disabled value=""
                              >No workflows - create one below</sl-option
                            >`
                          : humanWorkflows.map(
                              (p) =>
                                html`<sl-option value=${p.id}
                                  >${p.name}</sl-option
                                >`
                            )
                      }
                    `
              }
            </sl-select>
            <sl-button
              size="small"
              variant="text"
              @click=${() => {
                this._showWorkflowDialog = true;
              }}
            >
              <sl-icon slot="prefix" name="plus-lg"></sl-icon>
              New
            </sl-button>
          </div>

          ${
            this._approvalMode === 'ai' &&
            hasAdvanced &&
            !this._approvalWorkflowId
              ? html`<div
                  class="hint"
                  style="margin-top: var(--sl-spacing-small);"
                >
                  Select an existing AI workflow or create a new one to
                  configure model, prompt, confidence threshold, and fallback
                  behavior.
                </div>`
              : ''
          }
        </div>
      </div>
    `;
  }

  private _handleWorkflowDialogSaved(e: CustomEvent) {
    e.stopPropagation();
    const savedWorkflow = e.detail?.workflow;
    this._showWorkflowDialog = false;

    if (savedWorkflow?.id) {
      // Add the new workflow to the local list immediately so the sl-select
      // has a matching option before the parent's async refresh completes.
      if (!this.workflows.find((p) => p.id === savedWorkflow.id)) {
        this.workflows = [...this.workflows, savedWorkflow];
      }
      // Auto-select the newly created workflow
      this._approvalWorkflowId = savedWorkflow.id;
      // Detect approval mode from the saved workflow type
      this._approvalMode =
        savedWorkflow.approval_type === 'ai_driven' ? 'ai' : 'human';
    }

    // Notify parent to refresh the workflows list
    this.dispatchEvent(
      new CustomEvent('workflow-created', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private _handleWorkflowDialogClose(e: Event) {
    e.stopPropagation();
    this._showWorkflowDialog = false;
  }

  render() {
    if (this.open && !this.rule && this.presets.length) {
      return html`<sl-dialog
        label=${`Add rule for ${this.toolName}`}
        open
        @sl-request-close=${this._handleClose}
        style="--width: 560px;"
      >
        <code-rule-presets
          .serverId=${this.serverId}
          .presets=${this.presets}
          @code-rules-added=${() => this._handleClose()}
        ></code-rule-presets>
        <sl-button
          slot="footer"
          variant="text"
          size="small"
          @click=${() => {
            this.presets = [];
          }}
          >Custom condition</sl-button
        >
      </sl-dialog>`;
    }
    return html`
      <sl-dialog
        label="${this._isEditing ? 'Edit' : 'Add'} rule${
          this.toolName ? ` for ${this.toolName}` : ''
        }"
        ?open=${this.open}
        @sl-request-close=${this._handleClose}
        style="--width: 560px; --sl-panel-background-color: var(--sl-color-neutral-0);"
      >
        ${
          this._error
            ? html`<sl-alert
                variant="danger"
                open
                closable
                @sl-after-hide=${() => (this._error = null)}
              >
                <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                ${
                  this._error instanceof DuplicateAccessRuleError
                    ? html`${this._error.message}
                        <a href=${this._error.href}>Open existing rule</a>`
                    : this._error
                }
              </sl-alert>`
            : ''
        }

        <div class="form-group">
          <label id="rule-action-label">Action</label>
          ${this._renderActionCards()}
        </div>

        ${
          this._action === 'require_approval'
            ? this._renderApprovalSection()
            : ''
        }

        <sl-divider></sl-divider>

        <div class="form-group">
          ${ruleScope(this._scope, (scope) => {
            this._scope = scope;
            this._error = null;
          })}
          ${
            this.freeFormCode
              ? html`<p class="hint code-guidance">${CODE_RULE_GUIDANCE}</p>`
              : this._preservedExpression
                ? ''
                : html`<div class="hint">
                    ${this._scope === 'matching' ? 'Pick an argument of the tool and the values to match.' : ''}
                  </div>`
          }
          ${
            this._scope === 'every'
              ? html`<p class="rule-sentence" data-testid="rule-sentence">
                  ${reviewToolRule(this._action, this.toolName, this.serverName || 'built-in tools', null, this.workflows.find((w) => w.id === this._approvalWorkflowId)?.name)}
                </p>`
              : this._preservedExpression
                ? html`<div class="preserved-condition">
                    <p class="hint">
                      This saved expression is read-only in the simple editor.
                    </p>
                    ${this._renderSentence()}
                  </div>`
                : html`${this._renderHintChoices()}
                  ${this._renderConditionEditor()} ${this._renderSentence()}`
          }
        </div>

        ${
          this._action === 'deny'
            ? html`
                <div class="form-group">
                  <sl-textarea
                    label="Denial Message"
                    size="small"
                    rows="2"
                    value=${this._description}
                    @sl-input=${(e: Event) =>
                      (this._description = (e.target as any).value)}
                    placeholder="This operation is not allowed because..."
                    help-text="This message is returned to the AI agent when the call is denied."
                  ></sl-textarea>
                </div>
              `
            : ''
        }
        ${
          this._action === 'require_approval'
            ? html`
                <div class="form-group">
                  <sl-input
                    label="Description"
                    size="small"
                    value=${this._description}
                    @sl-input=${(e: Event) =>
                      (this._description = (e.target as any).value)}
                    placeholder="e.g., High-value transaction review"
                    help-text="Helps approvers understand why this rule exists."
                  ></sl-input>
                </div>
              `
            : ''
        }
        ${
          this._action === 'allow'
            ? html`
                <div class="form-group">
                  <sl-input
                    label="Description (optional)"
                    size="small"
                    value=${this._description}
                    @sl-input=${(e: Event) =>
                      (this._description = (e.target as any).value)}
                    placeholder="e.g., Low-risk read-only operations"
                  ></sl-input>
                </div>
              `
            : ''
        }
        ${
          this.features.policy_simulation && !this._scopeError()
            ? html`<policy-simulator
                .toolName=${this.toolName}
                .server=${this.serverName || 'builtin'}
                .recentCalls=${this._recentCalls}
                .focusField=${
                  this._hasAdvancedConditions
                    ? this._conditions[0]?.field || ''
                    : this._simpleField
                }
                .draftRule=${this._draftForTest()}
                .draftRuleId=${this.rule?.id}
                .toolSchema=${this.toolSchema}
              ></policy-simulator>`
            : ''
        }
        <div class="dialog-footer">
          <sl-button variant="default" @click=${this._handleClose}>
            Cancel
          </sl-button>
          <sl-button
            variant="primary"
            ?loading=${this._saving}
            ?disabled=${Boolean(this._scopeError())}
            @click=${this._handleSave}
          >
            ${this._isEditing ? 'Update rule' : 'Add rule'}
          </sl-button>
        </div>
      </sl-dialog>

      <approval-workflow-dialog
        ?open=${this._showWorkflowDialog}
        .existingPolicies=${this.workflows}
        .features=${this.features}
        @saved=${this._handleWorkflowDialogSaved}
        @close=${this._handleWorkflowDialogClose}
      ></approval-workflow-dialog>
    `;
  }
}
