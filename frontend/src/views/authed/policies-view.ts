import '../../components/code-rule-presets';
import {
  comparisonExpression,
  expressionError,
  isEveryCall,
  reviewToolRule,
  reviewModelRule,
  ruleScope,
  type Comparison,
  type Scope,
} from '../../utils/rule-review';
import { withoutApprovalMetadata } from '../../utils/approval-identity';
import {
  approvalRuleHref,
  isUnmatchedHookCall,
} from '../../utils/approval-question';
import {
  serverCoverage,
  type ServerCoverage,
  type ToolCoverage,
} from '../../utils/policy-tool-coverage';
import { parseDocument } from 'yaml';
import { CODE_RULE_GUIDANCE } from '../../utils/rule-words';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import '../../components/approval-readiness';
import { formatCallDuration } from '../../utils/duration';
import { parseUTCDate } from '../../utils/date';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { guard } from 'lit/directives/guard.js';
import {
  getToolRules,
  type ToolRuleIndexRow,
  getAccountAgents,
  getMCPServers,
  getApprovalRequest,
  getApprovalWorkflows,
  createToolConfiguration,
  getFeatures,
  fetchWithAuth,
  listModelIORules,
  createModelIORule,
  updateModelIORule,
  patchModelIORule,
  deleteModelIORule,
  createAccessRule,
  DuplicateAccessRuleError,
  updateAccessRule,
  deleteAccessRule,
  getUserProfile,
  listPolicyVersions,
  normalizePolicyDiff,
  normalizePolicyRollback,
} from '../../api';
import '../../components/capability-extension';
import { hasCapability } from '../../capabilities';
import type {
  AccessRule,
  ModelIORule,
  PolicyDiffResult,
  PolicyRollbackResult,
  PolicyVersion,
} from '../../api';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import type { RouterCommands, RouterLocation } from '../../router';
import { hasPermission } from '../../permissions';
import type { ApprovalWorkflow } from '../../components/tool-card';
import '../../components/policy-generate-dialog';
import '../../components/sensitive-data-panel';
import '../../components/policy-simulator';
import '../../components/governance-policy-panel';
import type {
  AgentOption,
  SensitiveDataPanel,
} from '../../components/sensitive-data-panel';
import '../../components/view-header';
import '../../components/permission-denied';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '@shoelace-style/shoelace/dist/components/range/range.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '../../table/table-pagination';
import '../../table/table-state';
import consoleStyles from '../../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { ruleActionLabel, ruleActionMeta } from '../../utils/rule-actions';
import {
  blockToForm,
  readSensitiveData,
} from '../../utils/sensitive-data-policy';

/**
 * Actions the rule dialog offers. `notify` (#959) is for model text rules
 * only: the call proceeds and policy owners are told. Tool rules never get it.
 */
type ModelIOFormAction = ModelIORule['conditions'][number]['action'];
type RuleTarget = 'tool' | ModelIORule['target'];

// Types for tool access rules
function toolOptionValue(tool: ToolRuleIndexRow): string {
  if (tool.missing_tool && tool.config_id)
    return JSON.stringify(['retired', tool.config_id]);
  return tool.source === 'mcp' && tool.source_id
    ? JSON.stringify([tool.source_id, tool.upstream_name ?? tool.name])
    : tool.source === 'agent'
      ? JSON.stringify(['agent', tool.name])
      : tool.name;
}

interface ToolAccessRule {
  missingTool?: boolean;
  managedAgentName?: string | null;
  toolValue: string;
  toolName: string;
  source: string;
  sourceId: string | null;
  sourceName: string;
  action: 'allow' | 'deny' | 'require_approval';
  workflowId: string | null;
  condition: string | null;
  isEnabled: boolean;
  configId: string | null;
  accessRuleId: string | null;
  accessRule: AccessRule | null;
}

// Diff and version shapes live in the API layer, which normalises what the
// endpoints actually return (see normalizePolicyVersions/normalizePolicyDiff).

interface CreateVersionRequest {
  description?: string;
  tag?: string;
}

/** Field names as POST /api/v1/policies/versions/prune reads them. */
interface PruneOptions {
  older_than_days?: number;
  keep_tagged?: boolean;
  keep_count?: number;
}

interface PruneResponse {
  deleted_count: number;
}

interface PolicyValidationError {
  path: string;
  message: string;
}

/**
 * Ready-made model rules. Picking one sets everything that has to agree:
 * which side of the call to match, the detectors that produce the facts, the
 * condition that reads those facts, and a suggested action.
 */
export const MODEL_IO_PRESETS = [
  {
    id: 'block-pii-prompts',
    label: 'Block PII in prompts',
    summary: 'Scan prompts for personal data and refuse the request.',
    target: 'model.request' as const,
    action: 'deny' as const,
    expression: 'pii.found == true',
    detectPii: true,
    detectInjection: false,
    detectModeration: false,
  },
  {
    id: 'flag-injection',
    label: 'Flag prompt injection',
    summary: 'Send likely injection attempts to a human instead of the model.',
    target: 'model.request' as const,
    action: 'require_approval' as const,
    expression: 'injection.score > 0.7',
    detectPii: false,
    detectInjection: true,
    detectModeration: false,
  },
  {
    id: 'block-flagged-completions',
    label: 'Block flagged completions',
    summary: 'Scan what the model returns and refuse moderated content.',
    target: 'model.response' as const,
    action: 'deny' as const,
    expression: 'moderation.flagged == true',
    detectPii: false,
    detectInjection: false,
    detectModeration: true,
  },
];

/** Entity types the PII detector scans when the form enables it. */
const DEFAULT_PII_TYPES = ['email', 'phone', 'credit_card'];

/**
 * Start the PII switch from the types the stored detector actually uses.
 * A rule authored as `pii: { types: [email] }` keeps its narrower scan when
 * it is opened and saved again, instead of quietly widening to every type.
 */
function piiTypesFor(
  pii: boolean | { types?: string[] } | null | undefined
): string[] {
  if (
    pii &&
    typeof pii === 'object' &&
    Array.isArray(pii.types) &&
    pii.types.length > 0
  ) {
    return [...pii.types];
  }
  return [...DEFAULT_PII_TYPES];
}

/** CEL when the expression uses CEL functions or operators. */
export function conditionTypeFor(expr: string): 'cel' | 'simple' {
  if (!expr) return 'simple';
  const lower = expr.toLowerCase();
  const celFunctions = [
    'contains(',
    'startswith(',
    'endswith(',
    'matches(',
    'exists(',
    'all(',
    'filter(',
    'map(',
    'size(',
    'type(',
    'has(',
    '.in(',
    ' in ',
  ];
  if (celFunctions.some((fn) => lower.includes(fn))) return 'cel';
  if (/&&|\|\||\?|\[|\{|(?<!=)!(?!=)/.test(expr)) return 'cel';
  return 'simple';
}

const ARGUMENT_PREVIEW_LENGTH = 96;

interface ArgumentCondition {
  name: string;
  literal: string;
  long: boolean;
  text: string | null;
  operator: 'equals' | 'startsWith' | 'contains';
  match: string;
  selected: boolean;
}

/** What each detector adds to the attributes a condition can read. */
const DETECTOR_FACTS: Array<{
  key: 'pii' | 'injection' | 'moderation' | 'classifier';
  label: string;
  facts: string[];
}> = [
  {
    key: 'pii',
    label: 'PII',
    facts: ['pii.found', 'pii.types_found'],
  },
  {
    key: 'injection',
    label: 'Injection',
    facts: ['injection.score', 'injection.matched_patterns'],
  },
  {
    key: 'moderation',
    label: 'Moderation',
    facts: ['moderation.flagged', 'moderation.categories'],
  },
  {
    key: 'classifier',
    label: 'Classifier',
    facts: [
      'classifier.flagged',
      'classifier.categories',
      'classifier.confidence',
    ],
  },
];

@customElement('policies-view')
export class PoliciesView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private _activeTab = 'rules';
  private _sensitivePanelVisited = false;
  /** Rule cards are paged: a busy account had 14,000px of them (#1585). */
  @state() private _rulePage = 0;
  /** 95 rules at 10 a page was ten pages to find one (F-05). */
  @state() private _rulePageSize = 25;
  /** Free text over the rule name, target and condition (F-05). */
  @state() private _ruleQuery = '';
  @state() private _ruleServer = '';
  private _savedDefaults: Record<string, unknown> | null = null;
  /** One decision, or '' for all (F-05). */
  @state() private _ruleDecision = '';
  @state() private _ruleFilter:
    'all' | 'tools' | 'model.request' | 'model.response' = 'all';
  @state() private _showGenerateDialog = false;
  @state() private _currentExportYaml = '';
  /** True when the last export read failed, so the editor is not trusted. */
  @state() private _currentExportFailed = false;
  @state() private _currentExportRetrying = false;
  @state() private _pendingSensitiveSave = false;
  @state() private _sensitiveAgents: AgentOption[] = [];
  @state() private _sensitiveServers: string[] = [];
  @state() private _sensitiveOptionsError = '';
  private _sensitiveOptionsLoaded = false;
  @state() private _tools: ToolRuleIndexRow[] = [];
  @state() private _expandedWorkflowRule = '';
  @state() private _approvalPolicies: ApprovalWorkflow[] = [];
  @state() private _loading = false;
  @state() private _error: string | null = null;
  @state() private _permissionDenied = false;
  /** Read-only governance editor for members without `manage_policies`. */
  @state() private _canManagePolicies = false;
  @state() private _canManageTools = false;
  @state() private _targetChosen = false;
  @state() private _scope: Scope = '';
  @state() private _customExpression = false;
  @state() private _comparison: Comparison = {
    field: '',
    operator: '==',
    value: '',
  };
  @state() private _switchNotice = '';
  private _editorOpened = 0;
  @state() private _canManageAccount = false;
  @state() private _features: { [key: string]: boolean | string[] } = {};

  // Access policies state
  @state() private _toolAccessRules: ToolAccessRule[] = [];

  // Model I/O content policies
  @state() private _modelIORules: ModelIORule[] = [];
  @state() private _showModelIODialog = false;
  @state() private _editingModelIOId: string | null = null;
  @state() private _editingAccessRule: AccessRule | null = null;
  @state() private _savingModelIO = false;
  @state() private _ruleDialogError: string | DuplicateAccessRuleError = '';
  @state() private _modelIOForm = {
    id: '',
    ruleType: 'model' as 'tool' | 'model',
    toolName: '',
    toolExpression: '',
    target: 'model.request' as 'model.request' | 'model.response',
    enabled: true,
    action: 'deny' as ModelIOFormAction,
    expression: 'pii.found == true',
    approvalWorkflow: '',
    detectPii: true,
    detectInjection: false,
    detectModeration: false,
    detectClassifier: false,
    classifierName: '',
    redactUpstream: false,
    onDetectorTimeout: 'deny' as 'allow' | 'deny',
    conditionMode: 'preset' as 'preset' | 'custom',
    presetId: MODEL_IO_PRESETS[0].id,
    idTouched: false,
    piiTypes: [...DEFAULT_PII_TYPES] as string[],
    // Fields the form does not surface but must write back unchanged: a PUT
    // replaces the whole rule, so dropping them would reset a YAML-authored
    // value such as `detector_timeout_ms: 30000` on every save.
    description: '',
    conditionDescription: '',
    conditionType: 'auto' as 'auto' | 'simple' | 'cel',
    detectorTimeoutMs: 500,
    moderationBackend: '',
    // Model rules can carry several conditions; the form edits the first and
    // carries the rest through untouched so an edit never drops them.
    extraConditions: [] as ModelIORule['conditions'],
  };

  // Policy files state
  @state() private _showDiffDialog = false;
  @state() private _diffResult: PolicyDiffResult | null = null;
  @state() private _pendingFile: File | null = null;
  @state() private _isUploading = false;
  @state() private _isExporting = false;

  // YAML tab: live editor over the active policy export.
  @state() private _showSimulation = false;
  @state() private _yamlDraft = '';
  @state() private _yamlDirty = false;
  @state() private _yamlValidating = false;
  @state() private _yamlErrors: PolicyValidationError[] = [];
  @state() private _yamlWarnings: string[] = [];
  @state() private _yamlNotice = '';
  /** True while an editor Save is waiting on the shared import diff dialog. */
  private _pendingYamlSave = false;

  @state() private _registryEntries: Array<{
    id: string;
    tool_name: string;
    mcp_server_id: string | null;
    server_label: string | null;
    server_name?: string | null;
    first_seen_agent_name?: string | null;
    state: 'pending' | 'approved' | 'denied';
    first_seen_at: string;
    first_seen_agent_id: string | null;
  }> = [];
  @state() private _registryFilter = '';
  @state() private _registryPage = 0;
  @state() private _registryLoading = false;
  @state() private _registryError = '';
  @state() private _registryDeciding = '';

  // Version management state
  @state() private _versions: PolicyVersion[] = [];
  @state() private _loadingVersions = false;
  // Tracks whether a version fetch has completed at least once. Distinct from
  // `_versions.length` so an account with zero saved versions does not retrigger
  // loadVersions() on every render (which caused an infinite fetch/render loop).
  @state() private _versionsLoaded = false;
  @state() private _selectedVersion: PolicyVersion | null = null;
  @state() private _expandedVersions: Set<string> = new Set();
  @state() private _showSaveVersionDialog = false;
  @state() private _showPruneDialog = false;
  @state() private _showTagDialog = false;
  @state() private _showRollbackDialog = false;
  @state() private _rollbackConfirmVisible = true;
  @state() private _rollbackPreview: PolicyRollbackResult | null = null;
  @state() private _savingVersion = false;
  @state() private _pruningVersions = false;
  @state() private _rollingBack = false;
  @state() private _taggingVersion = false;
  @state() private _deletingVersion = false;
  @state() private _versionForm = {
    description: '',
    tag: '',
  };
  @state() private _pruneForm = {
    keepDays: 30,
    keepTagged: true,
    minVersionsToKeep: 5,
  };
  @state() private _tagForm = {
    tag: '',
  };
  @state() private _versionToTag: PolicyVersion | null = null;
  @state() private _versionToRollback: PolicyVersion | null = null;
  /** Last render failure already reported, so one fault is not a toast storm. */
  private _renderErrorReported: string | null = null;

  static styles = [
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }

      .tabs-container {
        margin-bottom: var(--sl-spacing-large);
      }

      sl-tab-group {
        --indicator-color: var(--sl-color-primary-600);
      }

      sl-tab::part(base) {
        font-size: var(--sl-font-size-medium);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }

      sl-tab-panel {
        padding-top: var(--sl-spacing-large);
      }

      .table-scroll {
        overflow-x: auto;
      }
      .table-scroll table {
        width: 100%;
        border-collapse: collapse;
      }
      .table-scroll th,
      .table-scroll td {
        text-align: left;
        padding: var(--sl-spacing-small);
        border-bottom: 1px solid var(--console-hairline);
      }

      .policy-defaults {
        border-bottom: 1px solid var(--console-hairline);
        padding-bottom: var(--sl-spacing-large);
        margin-bottom: var(--sl-spacing-large);
      }

      .default-controls {
        display: grid;
        gap: var(--sl-spacing-medium);
      }

      .policy-defaults summary,
      .condition-reference summary {
        cursor: pointer;
        color: var(--console-meta-color);
      }

      .server-row {
        display: grid;
        grid-template-columns: minmax(140px, 1fr) 2fr auto;
        gap: var(--sl-spacing-small);
        align-items: center;
        width: 100%;
        min-height: 48px;
        border: 0;
        border-bottom: 1px solid var(--console-hairline);
        background: transparent;
        color: inherit;
        text-align: left;
        font: inherit;
        cursor: pointer;
      }

      .server-row:hover {
        background: var(--console-hover-tint);
      }
      .coverage-counts {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .rule-results,
      .source-heading {
        overflow-wrap: anywhere;
        margin: var(--sl-spacing-medium) 0;
      }
      .condition-reference {
        margin-bottom: var(--sl-spacing-small);
      }
      @media (max-width: 640px) {
        .server-row {
          grid-template-columns: 1fr auto;
          padding-block: 8px;
        }
        .server-row .coverage-counts {
          grid-row: 2;
          grid-column: 1 / -1;
        }
        .access-rule-card .access-rule-header {
          flex-direction: column;
          align-items: stretch;
        }
        .access-rule-info,
        .access-rule-actions {
          flex-wrap: wrap;
        }
        .access-rule-info {
          min-width: 0;
          overflow-wrap: anywhere;
        }
        .rule-menu {
          margin-left: auto;
        }
        .rule-search-row .rule-search,
        .rule-search-row .rule-decision {
          width: 100%;
          flex: 1 1 100%;
          min-width: 0;
        }
      }

      /* Access Policies Tab */
      /* Rules are hairline rows, not boxed cards with a gray header band
         (DESIGN.md "Surfaces": depth limit two, no filled boxes inside a
         card). The hover tint is transient. */
      .access-rules-list {
        display: flex;
        flex-direction: column;
      }

      .access-rule-card {
        border-bottom: 1px solid var(--console-hairline);
        cursor: pointer;
        padding: var(--sl-spacing-small) var(--sl-spacing-x-small);
      }

      .access-rule-card:hover {
        background: var(--console-hover-tint);
      }

      .access-rule-card.is-disabled .access-rule-name,
      .access-rule-card.is-disabled .rule-condition {
        color: var(--console-meta-color);
      }

      .access-rule-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
      }

      .rule-search-row {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .rule-search {
        flex: 0 1 320px;
      }

      .rule-decision {
        width: 180px;
      }

      .rule-search::part(form-control-label),
      .rule-decision::part(form-control-label) {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
      }

      .access-rule-details {
        display: flex;
        align-items: center;
        gap: 0.5rem;
      }
      .rule-condition {
        display: block;
        font-family: var(--sl-font-mono);
        font-size: 0.8125rem;
        line-height: 1.25rem;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }

      .access-rule-info {
        min-width: 0;
        flex-wrap: wrap;
        overflow-wrap: anywhere;
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
        flex: 1;
      }

      .access-rule-name {
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-900);
      }

      .access-rule-source {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .access-rule-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      /* Destructive last, and coloured only in the menu, per DESIGN.md. */
      .menu-danger::part(base) {
        color: var(--sl-color-danger-600);
      }

      .workflow-details {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        cursor: auto;
      }

      .workflow-details summary {
        cursor: pointer;
        color: var(--console-link-color);
      }

      .access-rule-details {
        padding-top: 2px;
      }

      .rule-filters {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      /* Sits under the target radio group: one 16px step (2 x the 8px
         base unit) separates the two controls. */
      .redact-upstream {
        display: block;
        margin-top: var(--sl-spacing-medium, 1rem);
      }

      .model-io-hint {
        font-size: 0.875rem;
        color: var(--console-help-color, var(--sl-color-neutral-800));
        max-width: var(--console-reading-width, 68ch);
        overflow-wrap: anywhere;
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-medium);
        line-height: 1.5;
      }

      /* YAML tab: live editor over the active policy */
      .yaml-load-error {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: 0.75rem;
        min-height: 72px;
        border-top: 1px solid var(--console-hairline);
        border-bottom: 1px solid var(--console-hairline);
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-body);
      }

      .yaml-editor-header {
        display: flex;
        flex-wrap: wrap;
        align-items: flex-start;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-small);
      }

      .yaml-editor-intro {
        min-width: 260px;
        flex: 1;
      }

      .yaml-editor-intro .model-io-hint {
        margin-bottom: 0;
      }

      .yaml-editor-title {
        font-size: var(--sl-font-size-medium);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-900);
        margin: 0 0 var(--sl-spacing-2x-small);
      }

      .yaml-editor-actions {
        display: flex;
        gap: var(--sl-spacing-x-small);
        flex-shrink: 0;
      }

      .yaml-editor::part(textarea) {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-small);
        line-height: 1.6;
      }

      .yaml-feedback {
        margin-top: var(--sl-spacing-small);
      }

      .yaml-error-list {
        margin: var(--sl-spacing-2x-small) 0 0;
        padding-left: var(--sl-spacing-large);
        font-size: var(--sl-font-size-small);
        line-height: 1.5;
      }

      /* Add rule dialog */
      .rule-dialog {
        --width: 36rem;
        --footer-spacing: 1rem;
        --body-spacing: 1rem 1.5rem;
        overflow-wrap: anywhere;
      }
      .rule-dialog.complex {
        --width: 48rem;
      }
      .rule-dialog::part(panel) {
        max-width: calc(100% - 1rem);
        max-height: calc(100dvh - 1rem);
      }
      .rule-dialog::part(footer) {
        border-top: 1px solid var(--console-hairline);
      }
      .rule-dialog .form-group {
        margin-bottom: 1.25rem;
      }
      .rule-dialog sl-radio-group::part(form-control-label),
      .rule-dialog .form-group label {
        margin-bottom: 0.5rem;
        font-size: 0.875rem;
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }
      .rule-dialog::part(body) {
        min-height: 0;
        overflow: auto;
        overscroll-behavior: contain;
        overflow-wrap: anywhere;
      }
      .call-argument {
        display: grid;
        gap: var(--sl-spacing-x-small);
        margin-bottom: var(--sl-spacing-small);
        min-width: 0;
        grid-template-columns: minmax(0, 1fr);
      }
      .call-argument pre,
      .call-argument code {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .call-argument pre {
        margin: var(--sl-spacing-x-small) 0;
      }
      .call-argument summary span {
        color: var(--console-link-color);
      }
      .rule-dialog sl-radio-group::part(form-control-input) {
        display: flex;
        gap: 0.75rem 1.25rem;
        flex-wrap: wrap;
      }
      .rule-dialog summary {
        cursor: pointer;
        font-weight: 500;
        font-size: 0.875rem;
        padding-block: 0.5rem;
      }
      .rule-dialog code,
      .rule-dialog sl-textarea::part(textarea) {
        font: 0.8125rem/1.25rem var(--sl-font-mono);
        overflow-wrap: anywhere;
      }
      .comparison {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
        gap: 0.75rem;
      }
      .comparison > * {
        min-width: 0;
      }
      .rule-review {
        margin-bottom: 0.75rem;
        text-align: left;
        color: var(--sl-color-neutral-900);
        font-size: var(--console-text-prose, 0.9375rem);
        line-height: var(--console-prose-leading, 1.4375rem);
        max-height: 18dvh;
        overflow: auto;
      }
      @media (max-height: 32rem), (max-width: 35rem) {
        .rule-dialog {
          --header-spacing: 0.5rem 1rem;
          --footer-spacing: 0.5rem 1rem;
          --body-spacing: 0.75rem 1rem;
        }
      }

      .preset-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .preset-card {
        display: flex;
        flex-direction: column;
        gap: 2px;
        text-align: left;
        padding: var(--sl-spacing-small);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-0);
        color: inherit;
        cursor: pointer;
        font: inherit;
        transition: border-color 0.15s ease-out;
      }

      .preset-card:hover {
        border-color: var(--sl-color-primary-400);
      }

      .preset-card.selected {
        border-color: var(--sl-color-primary-600);
        background: var(--sl-color-primary-50);
      }

      .preset-label {
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-900);
      }

      .preset-card:focus-visible {
        outline: 2px solid var(--sl-color-primary-700);
        outline-offset: 2px;
      }
      .preset-summary {
        font-size: var(--console-text-prose, 0.9375rem);
        line-height: var(--console-prose-leading, 1.4375rem);
        color: var(--sl-color-neutral-800);
      }
      .preset-card.selected .preset-summary {
        color: var(--sl-color-neutral-900);
      }
      .detector-facts {
        margin: 0.5rem 0 0;
        padding-left: 1.25rem;
        font-size: 0.875rem;
        line-height: 1.25rem;
        color: var(--console-help-color, var(--sl-color-neutral-800));
      }
      .model-io-hint code {
        font-size: 0.8125rem;
      }

      .detector-row {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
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

      /* Policy Files Tab */
      .policy-files-container {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      /* Diff view */
      .diff-container {
        max-height: 400px;
        overflow-y: auto;
      }

      .diff-section {
        margin-bottom: var(--sl-spacing-large);
      }

      .diff-section-title {
        font-weight: var(--sl-font-weight-semibold);
        margin-bottom: var(--sl-spacing-small);
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      .diff-item {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        margin: var(--sl-spacing-2x-small) 0;
        border-radius: var(--sl-border-radius-small);
        font-size: var(--sl-font-size-small);
      }

      .diff-item.added {
        background: var(--sl-color-success-100);
        border-left: 3px solid var(--sl-color-success-600);
      }

      .diff-item.removed {
        background: var(--sl-color-danger-100);
        border-left: 3px solid var(--sl-color-danger-600);
      }

      .diff-item.modified {
        background: var(--sl-color-warning-100);
        border-left: 3px solid var(--sl-color-warning-600);
      }

      /* Loading */
      .loading-container {
        display: flex;
        justify-content: center;
        align-items: center;
        min-height: 200px;
      }

      /* Form styles */
      .form-field {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      .form-label {
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-700);
      }

      .form-row {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: var(--sl-spacing-medium);
      }

      /* Dialog styles */
      sl-dialog::part(panel) {
        max-width: 600px;
      }

      .dialog-footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
      }

      /* Version management styles */
      .versions-section {
        margin-top: var(--sl-spacing-large);
      }

      .versions-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: var(--sl-spacing-medium);
      }

      .versions-header h3 {
        margin: 0;
        font-size: var(--sl-font-size-large);
        font-weight: var(--sl-font-weight-semibold);
      }

      .versions-actions {
        display: flex;
        gap: var(--sl-spacing-small);
      }

      .version-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .version-item {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        overflow: hidden;
        background: var(--sl-color-neutral-0);
      }

      .version-item.active {
        border-color: var(--sl-color-primary-400);
        border-width: 2px;
      }

      .version-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
        cursor: pointer;
        transition: background 0.2s;
      }

      .version-header:hover {
        background: var(--sl-color-neutral-100);
      }

      .version-info {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
        flex: 1;
      }

      .version-number {
        font-weight: var(--sl-font-weight-bold);
        font-size: var(--sl-font-size-medium);
        color: var(--sl-color-neutral-900);
        min-width: 60px;
      }

      .version-meta {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }

      .version-description {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-700);
      }

      .version-date {
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color);
      }

      .version-badges {
        display: flex;
        gap: var(--sl-spacing-x-small);
        align-items: center;
      }

      .version-actions {
        display: flex;
        gap: var(--sl-spacing-2x-small);
        align-items: center;
      }

      .version-details {
        padding: var(--sl-spacing-medium);
        border-top: 1px solid var(--sl-color-neutral-200);
        background: var(--sl-color-neutral-0);
      }

      .version-stats {
        display: flex;
        gap: var(--sl-spacing-large);
        flex-wrap: wrap;
      }

      .version-stat {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .version-stat sl-icon {
        color: var(--console-meta-color);
      }

      .empty-versions {
        text-align: center;
        padding: var(--sl-spacing-2x-large);
        color: var(--console-meta-color);
      }

      .rollback-preview {
        margin-top: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
        border-radius: var(--sl-border-radius-medium);
      }

      .rollback-warning {
        display: flex;
        align-items: flex-start;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-warning-100);
        border-radius: var(--sl-border-radius-medium);
        margin-bottom: var(--sl-spacing-medium);
      }

      .rollback-warning sl-icon {
        color: var(--sl-color-warning-700);
        flex-shrink: 0;
      }
    `,
  ];

  /**
   * An unsaved YAML draft is not lost to a click on the nav (03-25): the
   * same discard question the flow form asks.
   */
  async onBeforeLeave(_location: RouterLocation, commands: RouterCommands) {
    if (!this._yamlDirty) return;
    if (!(await this._confirmDiscardYaml())) return commands.prevent();
    this._yamlDirty = false;
  }

  private _confirmDiscardYaml(): Promise<boolean> {
    return confirmDialog({
      title: 'Discard unsaved changes?',
      message: 'Your policy YAML has unsaved changes.',
      detail: 'Leave without saving these changes?',
      confirmLabel: 'Discard changes',
      variant: 'danger',
    });
  }

  private _beforeUnload = (event: BeforeUnloadEvent): void => {
    if (!this._yamlDirty) return;
    event.preventDefault();
    event.returnValue = '';
  };

  disconnectedCallback() {
    window.removeEventListener('beforeunload', this._beforeUnload);
    super.disconnectedCallback();
  }

  connectedCallback() {
    super.connectedCallback();
    window.addEventListener('beforeunload', this._beforeUnload);
    const accessTab = new URLSearchParams(window.location.search).get('tab');
    if (
      accessTab === 'access-rules' ||
      accessTab === 'files' ||
      accessTab === 'governance' ||
      accessTab === 'sensitive-data'
    )
      this._activeTab = accessTab;
    // Settings > Compliance links straight to the redaction settings.
    if (accessTab === 'sensitive-data') void this._loadSensitiveOptions();
    void this._loadIfPermitted();
  }

  /**
   * Failures on this page used to be invisible while a dialog was open: the
   * inline alert renders behind the modal. Every failure now also raises a
   * toast, which sits above the dialog, and the inline alert stays for the
   * operator who scrolls back.
   */
  private _reportError(error: unknown, fallback: string): void {
    const message =
      (error instanceof Error && error.message) ||
      (typeof error === 'string' && error) ||
      fallback;
    this._error = message;
    showToast(message, 'danger');
  }

  /**
   * A render that throws leaves the page half drawn and silent: Lit aborts
   * the update, so every part after the failure (here: all the dialogs) keeps
   * its last value and clicking a button appears to do nothing. Report the
   * failure once instead of letting it surface as an unhandled rejection, and
   * keep accepting updates so the rest of the console still works.
   */
  protected performUpdate(): void | Promise<unknown> {
    try {
      const result = super.performUpdate();
      // The page drew: forget the last fault so a fresh one is reported
      // again instead of being swallowed as a repeat.
      this._renderErrorReported = null;
      return result;
    } catch (error) {
      const message =
        error instanceof Error ? error.message : 'Unexpected render error';
      // The exception text is for whoever reads the console, not for the
      // operator: the toast says what happened and what to do about it.
      console.error('Policies view failed to render:', error);
      if (this._renderErrorReported !== message) {
        this._renderErrorReported = message;
        showToast(
          'The policies page could not finish drawing. Reload to try again, and tell us if it keeps happening.',
          'danger'
        );
      }
      return undefined;
    }
  }

  /**
   * A gated route must not fetch. The shell hides the outlet, but a routed
   * view is a light-DOM child and stays connected, so the view checks the
   * viewer's permissions itself before asking for tools, workflows or rules.
   * An unreadable profile is not a denial: the API gates every call anyway.
   */
  private async _loadIfPermitted() {
    // Set before the first await so the view reads as loading from its first
    // render, as it did when connectedCallback fetched straight away.
    this._loading = true;
    try {
      const profile = await getUserProfile();
      if (!hasPermission(profile?.permissions, 'view_policies')) {
        this._permissionDenied = true;
        this._loading = false;
        return;
      }
      this._canManageTools = hasPermission(
        profile?.permissions,
        'manage_tools'
      );
      this._canManagePolicies = hasPermission(
        profile?.permissions,
        'manage_policies'
      );
      this._canManageAccount = hasPermission(
        profile?.permissions,
        'manage_account'
      );
    } catch {
      // Keep the list readable, but don't open editors without a permission check.
      this._canManageTools = this._canManagePolicies = false;
    }
    await this.loadData();
    if (!this._error) this._openRuleLink(new URLSearchParams(location.search));
    const id = new URLSearchParams(location.search).get('from_approval');
    if (id && !this._error && this._canManageTools) {
      try {
        const request = await getApprovalRequest(id);
        const matches = this._tools.filter(
          (tool) =>
            tool.name === request.tool_name &&
            (!isUnmatchedHookCall(request) ||
              (tool.source === 'agent' && !tool.missing_tool)) &&
            (request.tool_configuration_id
              ? tool.config_id === request.tool_configuration_id
              : !request.server_name ||
                tool.source_name === request.server_name)
        );
        if (matches.length !== 1 || !approvalRuleHref(request)) {
          throw new Error(
            'The original tool or call arguments are unavailable.'
          );
        }
        const context = request.rule_context;
        const needsAnchor =
          context?.source === 'tool_access_rule' ||
          context?.source === 'rule_evaluation_error';
        const origin = needsAnchor
          ? matches[0].access_rules?.find(
              (rule) => rule.id === context.rule_id && rule.is_enabled
            )
          : undefined;
        if (
          needsAnchor &&
          (!origin ||
            (context.source === 'tool_access_rule' &&
              origin.action !== 'require_approval'))
        ) {
          throw new Error('The original approval rule has changed.');
        }
        this.openModelIODialog();
        this._targetChosen = true;
        this._approvalTool = matches[0];
        if (origin) {
          this._approvalRulePosition = {
            before_approval_rule_id: origin.id,
            before_rule_action: origin.action,
          };
        }
        this._argumentConditions = Object.entries(
          withoutApprovalMetadata(request.tool_args)
        ).map(([name, value]) => {
          const literal = JSON.stringify(value);
          const text = typeof value === 'string' ? value : null;
          const long =
            literal.length > ARGUMENT_PREVIEW_LENGTH ||
            Boolean(text?.includes('\n'));
          return {
            name,
            literal,
            long,
            text,
            selected: !long,
            operator: 'equals',
            match: text?.slice(0, 32) || '',
          };
        });
        this._patchModelIOForm({
          ruleType: 'tool',
          toolName: toolOptionValue(matches[0]),
          action: 'require_approval',
          approvalWorkflow:
            this._approvalPolicies.find(
              (p) => p.id === request.approval_workflow_id
            )?.name || '',
          toolExpression: this._selectedArgumentExpression(),
        });
        this._scope = this._argumentConditions.length ? 'matching' : '';
      } catch (error) {
        this._reportError(error, 'Could not open the call as a rule');
      }
    }
  }

  /** A query-only link in the Policies editor reuses the mounted view. */
  onAfterEnter(location: RouterLocation): void {
    if (!this._loading && !this._permissionDenied && !this._error)
      this._openRuleLink(location.searchParams);
  }

  private _openRuleLink(params: URLSearchParams): void {
    const ruleId = params.get('rule');
    const toolRule = ruleId
      ? this._toolAccessRules.find((rule) => rule.accessRuleId === ruleId)
      : undefined;
    if (ruleId && !toolRule) {
      showToast('This rule could not be found.', 'warning');
      return;
    }
    const server = toolRule?.sourceId || params.get('server') || '';
    const name = params.get('tool');
    if (!server && !toolRule && !name) {
      this._ruleServer = '';
      return;
    }
    this._ruleFilter = 'all';
    this._rulePage = 0;
    this._ruleQuery = '';
    this._ruleDecision = '';
    const exists = this._tools.some(
      (tool) =>
        !tool.missing_tool && tool.source === 'mcp' && tool.source_id === server
    );
    this._ruleServer = server === 'other' || exists ? server : '';
    if (toolRule) this.openModelIODialog({ toolRule });
    else if (name && this._canManageTools) {
      const matches = this._tools.filter(
        (t) =>
          !t.missing_tool &&
          t.name === name &&
          (server ? t.source_id === server : t.source === 'builtin')
      );
      this.openModelIODialog();
      this._chooseTarget('tool');
      if (matches.length === 1)
        this._patchModelIOForm({ toolName: toolOptionValue(matches[0]) });
      else
        this._ruleDialogError =
          'The original tool is unavailable. Choose a tool and server.';
    }
  }

  private _approvalRulePosition?: {
    before_approval_rule_id: string;
    before_rule_action: AccessRule['action'];
  };
  private _approvalTool: ToolRuleIndexRow | null = null;
  @state() private _argumentConditions: ArgumentCondition[] = [];

  private _selectedArgumentExpression(): string {
    return this._argumentConditions
      .filter((item) => item.selected)
      .map((item) => {
        const field = `args[${JSON.stringify(item.name)}]`;
        return item.operator === 'equals'
          ? `${field} == ${item.literal}`
          : `${field}.${item.operator}(${JSON.stringify(item.match)})`;
      })
      .join(' && ');
  }

  private async loadData() {
    this._loading = true;
    this._error = null;

    try {
      const [tools, policies, featuresResponse, modelIORules] =
        await Promise.all([
          getToolRules(),
          getApprovalWorkflows(),
          getFeatures(),
          listModelIORules(),
          this._refreshCurrentExport(),
        ]);

      this._tools = tools;
      this._approvalPolicies = policies;
      this._features = featuresResponse.features || {};
      if (
        this._activeTab === 'governance' &&
        !hasCapability(this._features, 'governance_review')
      ) {
        this._activeTab = 'rules';
      }
      this._modelIORules = modelIORules;

      // One row per access rule. Tools with a config but no rules keep a
      // derived row so a disabled tool or a workflow-only config still shows.
      this._toolAccessRules = this._tools.flatMap((tool): ToolAccessRule[] => {
        const accessRules = tool.access_rules ?? [];
        if (accessRules.length > 0) {
          return accessRules.map((rule) => ({
            toolName: tool.name,
            missingTool: tool.missing_tool,
            managedAgentName: tool.managed_agent_name,
            toolValue: toolOptionValue(tool),
            source: tool.source,
            sourceId: tool.source_id,
            sourceName: tool.source_name,
            action: rule.action,
            workflowId: rule.approval_workflow_id,
            condition: rule.condition_expression,
            isEnabled: rule.is_enabled,
            configId: tool.config_id,
            accessRuleId: rule.id,
            accessRule: rule,
          }));
        }
        if (
          !tool.config_id ||
          (tool.source === 'mcp' &&
            tool.is_enabled &&
            !tool.approval_workflow_id)
        ) {
          return [];
        }
        return [
          {
            toolName: tool.name,
            missingTool: tool.missing_tool,
            managedAgentName: tool.managed_agent_name,
            toolValue: toolOptionValue(tool),
            source: tool.source,
            sourceId: tool.source_id,
            sourceName: tool.source_name,
            action: tool.approval_workflow_id
              ? 'require_approval'
              : tool.is_enabled
                ? 'allow'
                : 'deny',
            workflowId: tool.approval_workflow_id,
            condition: tool.has_approval_condition ? '(condition set)' : null,
            isEnabled: tool.is_enabled,
            configId: tool.config_id,
            accessRuleId: null,
            accessRule: null,
          },
        ];
      });
    } catch (err: any) {
      this._reportError(err, 'Failed to load data');
      console.error('Error loading policies data:', err);
    } finally {
      this._loading = false;
    }
  }

  private async _refreshCurrentExport(): Promise<boolean> {
    this._savedDefaults = null;
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/export?format=yaml'
      );
      if (!response.ok) {
        this._currentExportYaml = '';
        this._currentExportFailed = true;
        return false;
      }
      this._currentExportYaml = await response.text();
      this._currentExportFailed = false;
      this._savedDefaults = this._policyDefaults(this._currentExportYaml);
      // An edited draft is the user's work: only resync when it is untouched.
      if (!this._yamlDirty) {
        this._yamlDraft = this._currentExportYaml;
      }
      return true;
    } catch {
      this._currentExportYaml = '';
      this._currentExportFailed = true;
      return false;
    }
  }

  /** Nothing to validate or save: the export failed and nothing was typed. */
  private get _yamlUnavailable(): boolean {
    return this._currentExportFailed && !this._yamlDirty;
  }

  private _retryCurrentExport = async () => {
    this._currentExportRetrying = true;
    try {
      await this._refreshCurrentExport();
    } finally {
      this._currentExportRetrying = false;
    }
  };

  /**
   * Describe a change always works against the policy that is live right now,
   * so the model diffs against reality rather than a stale export.
   */
  private _openGenerateDialog = async () => {
    this._error = null;
    const loaded = await this._refreshCurrentExport();
    if (!loaded) {
      this._error =
        'Could not load the current policy YAML, so there is nothing to ' +
        'describe a change against. Try again in a moment.';
      return;
    }
    this._showGenerateDialog = true;
  };

  private _emptyModelIOForm() {
    const preset = MODEL_IO_PRESETS[0];
    return {
      id: '',
      ruleType: 'model' as 'tool' | 'model',
      toolName: '',
      toolExpression: '',
      target: preset.target as 'model.request' | 'model.response',
      enabled: true,
      action: preset.action as ModelIOFormAction,
      expression: preset.expression,
      approvalWorkflow: '',
      detectPii: preset.detectPii,
      detectInjection: preset.detectInjection,
      detectModeration: preset.detectModeration,
      detectClassifier: false,
      classifierName: '',
      redactUpstream: false,
      onDetectorTimeout: 'deny' as 'allow' | 'deny',
      conditionMode: 'preset' as 'preset' | 'custom',
      presetId: preset.id,
      idTouched: false,
      piiTypes: [...DEFAULT_PII_TYPES],
      description: '',
      conditionDescription: '',
      conditionType: 'auto' as 'auto' | 'simple' | 'cel',
      detectorTimeoutMs: 500,
      moderationBackend: '',
      extraConditions: [] as ModelIORule['conditions'],
    };
  }

  private openModelIODialog(
    rule: ModelIORule | { toolRule: ToolAccessRule } | null = null
  ) {
    if (
      this._loading ||
      (rule
        ? 'toolRule' in rule
          ? !this._canManageTools
          : !this._canManagePolicies
        : !this._canManagePolicies && !this._canManageTools)
    ) {
      showToast('You need permission to manage this type of rule.', 'warning');
      return;
    }
    this._editorOpened = performance.now();
    this._targetChosen = Boolean(rule);
    this._switchNotice = '';
    this._scope = '';
    this._customExpression = false;
    this._comparison = { field: '', operator: '==', value: '' };
    this._approvalTool = null;
    this._approvalRulePosition = undefined;
    this._argumentConditions = [];
    this._ruleDialogError = '';
    this._editingAccessRule = null;
    if (rule && 'toolRule' in rule) {
      const toolRule = rule.toolRule;
      this._editingModelIOId = null;
      this._editingAccessRule = toolRule.accessRule;
      const workflowName =
        this._approvalPolicies.find(
          (policy) => policy.id === toolRule.workflowId
        )?.name || '';
      this._modelIOForm = {
        ...this._emptyModelIOForm(),
        ruleType: 'tool',
        toolName: toolRule.toolValue,
        action: toolRule.action,
        toolExpression: toolRule.accessRule?.condition_expression ?? '',
        enabled: toolRule.isEnabled,
        approvalWorkflow: workflowName,
        conditionMode: 'custom',
        presetId: '',
        idTouched: true,
      };
    } else if (rule) {
      const [condition, ...extraConditions] = rule.conditions ?? [];
      const action = (condition?.action || 'deny') as ModelIOFormAction;
      const moderation = rule.detectors?.moderation;
      this._editingModelIOId = rule.id;
      this._modelIOForm = {
        id: rule.id,
        ruleType: 'model',
        toolName: '',
        toolExpression: '',
        target: rule.target,
        enabled: rule.enabled !== false,
        action,
        expression: condition?.expression || '',
        // Carry fields this form does not edit so the whole-rule PUT keeps
        // them instead of nulling or resetting them.
        description: rule.description || '',
        conditionDescription: condition?.description || '',
        // A rule stored as `simple` before the backend guard existed may hold
        // a CEL expression. Seed "auto" so an untouched legacy rule heals to
        // CEL on save instead of being rejected with a 422.
        conditionType:
          condition?.condition_type === 'simple' &&
          conditionTypeFor(condition?.expression || '') === 'cel'
            ? 'auto'
            : condition?.condition_type || 'auto',
        detectorTimeoutMs: rule.detector_timeout_ms ?? 500,
        moderationBackend:
          moderation && typeof moderation === 'object'
            ? moderation.backend || ''
            : '',
        approvalWorkflow: rule.approval_workflow || '',
        detectPii: Boolean(rule.detectors?.pii),
        detectInjection: Boolean(rule.detectors?.injection),
        detectModeration: Boolean(rule.detectors?.moderation),
        detectClassifier: Boolean(rule.detectors?.classifier),
        classifierName: rule.detectors?.classifier?.name || '',
        redactUpstream: rule.redact_upstream === true,
        onDetectorTimeout: rule.on_detector_timeout || 'deny',
        // An existing rule is shown as it is stored, not as a preset.
        conditionMode: 'custom',
        presetId: '',
        idTouched: true,
        piiTypes: piiTypesFor(rule.detectors?.pii),
        extraConditions,
      };
    } else {
      this._editingModelIOId = null;
      this._modelIOForm = this._emptyModelIOForm();
    }
    if (rule) {
      const expression =
        'toolRule' in rule
          ? this._modelIOForm.toolExpression
          : this._modelIOForm.expression;
      this._scope =
        expression.trim() && !isEveryCall(expression) ? 'matching' : 'every';
      this._customExpression = true;
    }
    this._showModelIODialog = true;
  }

  private closeModelIODialog() {
    if (
      ['rule', 'tool'].some((key) =>
        new URLSearchParams(location.search).has(key)
      )
    )
      this._setServerLocation(this._ruleServer);
    this._showModelIODialog = false;
    this._argumentConditions = [];
    this._approvalTool = null;
    this._approvalRulePosition = undefined;
    this._editingModelIOId = null;
    this._editingAccessRule = null;
    this._ruleDialogError = '';
  }

  /**
   * Only Cancel, the close button, or Escape may dismiss the rule dialog.
   * Overlay clicks are too easy to trigger while filling a long form, and
   * inner controls must never be able to close it at all.
   */
  private _handleModelIORequestClose = (event: CustomEvent) => {
    if (
      this._savingModelIO ||
      (event.detail as { source?: string })?.source === 'overlay'
    ) {
      event.preventDefault();
      return;
    }
    this.closeModelIODialog();
  };

  private _patchModelIOForm(patch: Partial<typeof this._modelIOForm>) {
    if (this._savingModelIO) return;
    const next = { ...this._modelIOForm, ...patch };
    // Classifiers and upstream rewriting exist only on model.request; the
    // server rejects them elsewhere with a 422.
    if (patch.target && patch.target !== this._modelIOForm.target) {
      next.classifierName = '';
      if (next.target !== 'model.request') {
        next.detectClassifier = false;
        next.redactUpstream = false;
      }
    }
    // Tool rules have no notify or redact action; fall back to the dialog's default.
    if (
      next.ruleType === 'tool' &&
      (next.action === 'notify' || next.action === 'redact')
    ) {
      next.action = 'deny';
    }
    this._ruleDialogError = '';
    this._modelIOForm = next;
  }

  /** A preset fills in target, detectors, condition, and suggested action. */
  private _applyPreset(presetId: string) {
    const preset = MODEL_IO_PRESETS.find((item) => item.id === presetId);
    if (!preset) {
      return;
    }
    this._scope = 'matching';
    this._patchModelIOForm({
      presetId,
      approvalWorkflow: '',
      redactUpstream: false,
      classifierName: '',
      conditionMode: 'preset',
      ruleType: 'model',
      target: preset.target,
      action: preset.action,
      expression: preset.expression,
      detectPii: preset.detectPii,
      detectInjection: preset.detectInjection,
      detectModeration: preset.detectModeration,
      detectClassifier: false,
      piiTypes: [...DEFAULT_PII_TYPES],
      conditionDescription: '',
      conditionType: 'auto',
      extraConditions: [],
      id:
        this._modelIOForm.idTouched && this._modelIOForm.id.trim()
          ? this._modelIOForm.id
          : this._suggestId(preset.id),
    });
  }

  /**
   * Switching back to "Start from a preset" must re-apply that preset.
   * Otherwise a custom expression can linger while the highlighted card
   * still looks selected, and Save would persist a mismatch.
   */
  private _setConditionMode(mode: 'preset' | 'custom') {
    if (mode === 'preset') {
      const matching =
        MODEL_IO_PRESETS.find(
          (item) => item.id === this._modelIOForm.presetId
        ) ||
        MODEL_IO_PRESETS.find(
          (item) => item.target === this._modelIOForm.target
        ) ||
        MODEL_IO_PRESETS[0];
      this._applyPreset(matching.id);
      return;
    }
    this._patchModelIOForm({ conditionMode: mode });
  }

  /**
   * Detectors only produce facts; the condition decides when a rule fires.
   * Warn about the two ways those halves can disagree.
   */
  private _modelIOFormWarnings(): string[] {
    const form = this._modelIOForm;
    if (form.ruleType !== 'model') {
      return [];
    }
    const warnings: string[] = [];
    const enabled: Record<string, boolean> = {
      pii: form.detectPii,
      injection: form.detectInjection,
      moderation: form.detectModeration,
      classifier: form.detectClassifier,
    };
    for (const detector of DETECTOR_FACTS) {
      if (
        form.expression.includes(`${detector.key}.`) &&
        !enabled[detector.key]
      ) {
        warnings.push(
          `The condition reads ${detector.key}.* but the ${detector.label} ` +
            'detector is off, so that fact is never produced and the rule ' +
            'never fires.'
        );
      }
    }
    if (!form.expression.trim() && this._scope === 'matching') {
      warnings.push(
        'Add a condition. An empty condition matches every scanned request.'
      );
    }
    return warnings;
  }

  private buildModelIORuleFromForm(): ModelIORule {
    const form = this._modelIOForm;
    const detectors: ModelIORule['detectors'] = {};
    if (form.detectPii) {
      detectors.pii = {
        types:
          form.piiTypes.length > 0
            ? [...form.piiTypes]
            : [...DEFAULT_PII_TYPES],
      };
    }
    if (form.detectInjection) {
      detectors.injection = true;
    }
    if (form.detectModeration) {
      detectors.moderation = form.moderationBackend
        ? { backend: form.moderationBackend }
        : true;
    }
    if (
      form.target === 'model.request' &&
      form.detectClassifier &&
      form.classifierName
    ) {
      detectors.classifier = { name: form.classifierName };
    }
    // The backend defaults a condition to `simple`, so a CEL expression saved
    // without its type would be evaluated by the wrong engine. Send the type
    // the same way tool rules do. Only an explicit Every call uses true.
    const expression =
      this._scope === 'every' ? 'true' : form.expression.trim();
    const primaryCondition = {
      expression,
      action: form.action,
      condition_type:
        form.conditionType === 'auto'
          ? conditionTypeFor(form.expression)
          : form.conditionType,
      description: form.conditionDescription.trim() || null,
    };
    // Conditions after the first are edited elsewhere (or imported as YAML);
    // keep them, with a type, so an edit does not delete them. A condition
    // stored as `simple` but written in CEL has to be healed here too: this
    // form edits only the first condition, and the backend guard rejects a
    // `simple` CEL expression with 422. The primary condition is seeded to
    // "auto" when the rule is opened, so this mirrors that heal.
    const extraConditions = form.extraConditions.map((condition) => {
      const detected = conditionTypeFor(condition.expression);
      const stored = condition.condition_type;
      return {
        ...condition,
        condition_type:
          stored === 'simple' && detected === 'cel'
            ? 'cel'
            : stored || detected,
      };
    });
    return {
      id: form.id.trim(),
      target: form.target,
      enabled: form.enabled,
      description: form.description.trim() || null,
      approval_workflow: form.approvalWorkflow || null,
      detectors,
      detector_timeout_ms: form.detectorTimeoutMs,
      on_detector_timeout: form.onDetectorTimeout,
      redact_upstream: form.target === 'model.request' && form.redactUpstream,
      conditions: [primaryCondition, ...extraConditions],
    };
  }

  private async saveModelIORule() {
    if (this._savingModelIO) return;
    const problem = this._ruleProblem();
    if (problem) {
      this._ruleDialogError = problem;
      return;
    }
    const form = this._modelIOForm;
    if (form.ruleType === 'tool') {
      await this.saveToolRuleFromForm();
      return;
    }
    const rule = this.buildModelIORuleFromForm();
    this._savingModelIO = true;
    try {
      if (this._editingModelIOId) {
        await updateModelIORule(this._editingModelIOId, rule);
      } else {
        await createModelIORule(rule);
      }
      this.closeModelIODialog();
      await this.loadData();
    } catch (err: any) {
      this._ruleDialogError = err.message || 'Failed to save model I/O rule';
    } finally {
      this._savingModelIO = false;
    }
  }

  private async saveToolRuleFromForm() {
    const problem = this._ruleProblem();
    if (problem) {
      this._ruleDialogError = problem;
      return;
    }
    const form = this._modelIOForm;
    const action = form.action;
    if (action === 'redact' || action === 'notify') {
      this._ruleDialogError =
        'This action is only available for model text rules.';
      return;
    }
    const tool = this._selectedTool;
    if (!tool) {
      this._ruleDialogError = 'Choose a tool';
      return;
    }
    this._savingModelIO = true;
    try {
      let configId = tool.config_id;
      if (!configId) {
        const created = await createToolConfiguration({
          tool_name: tool.name,
          upstream_name: tool.upstream_name,
          tool_source: tool.source,
          mcp_server_id: tool.source_id,
          is_enabled: action !== 'deny' || Boolean(form.toolExpression.trim()),
          approval_workflow_id:
            action === 'require_approval' && !form.toolExpression.trim()
              ? this._approvalPolicies.find(
                  (p) => p.name === form.approvalWorkflow
                )?.id ||
                this._approvalPolicies.find((p) => p.is_default)?.id ||
                null
              : null,
          account_id: '',
        });
        configId = created.id;
      }
      const saved = this._editingAccessRule;
      const sameCondition =
        saved && form.toolExpression === (saved.condition_expression ?? '');
      const payload = {
        action,
        condition_expression: sameCondition
          ? saved.condition_expression
          : form.toolExpression.trim() || null,
        condition_type: this._toolConditionType(),
        is_enabled: form.enabled,
        ...this._approvalRulePosition,
        approval_workflow_id:
          action === 'require_approval'
            ? this._approvalPolicies.find(
                (p) => p.name === form.approvalWorkflow
              )?.id || null
            : null,
      };
      if (saved) {
        await updateAccessRule(saved.id, payload);
      } else if (configId) {
        await createAccessRule(configId, payload);
      }
      this.closeModelIODialog();
      await this.loadData();
    } catch (err: any) {
      this._ruleDialogError =
        err instanceof DuplicateAccessRuleError
          ? err
          : err.message || 'Failed to save tool rule';
    } finally {
      this._savingModelIO = false;
    }
  }

  /** The generate dialog saved its proposal itself; show the new state. */
  private _onGeneratedSaved = async () => {
    this._showGenerateDialog = false;
    this._yamlDirty = false;
    await this.loadData();
  };

  private async toggleModelIOEnabled(rule: ModelIORule) {
    try {
      await patchModelIORule(rule.id, { enabled: !(rule.enabled !== false) });
      await this.loadData();
    } catch (err: any) {
      this._reportError(err, 'Failed to update model I/O rule');
    }
  }

  private async removeModelIORule(rule: ModelIORule) {
    const confirmed = await confirmDialog({
      title: 'Delete rule',
      message: `Delete model I/O rule "${rule.id}"?`,
      detail:
        'Traffic this rule matched is allowed again as soon as it is gone. ' +
        'This cannot be undone.',
      confirmLabel: 'Delete rule',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    try {
      await deleteModelIORule(rule.id);
      showToast(`Deleted ${rule.id}.`, 'success');
      await this.loadData();
    } catch (err: any) {
      this._reportError(err, 'Failed to delete model I/O rule');
    }
  }

  private async toggleToolAccessRule(rule: ToolAccessRule) {
    if (!rule.accessRuleId) {
      return;
    }
    try {
      await updateAccessRule(rule.accessRuleId, {
        is_enabled: !rule.isEnabled,
      });
      await this.loadData();
    } catch (err: any) {
      this._reportError(err, 'Failed to update tool rule');
    }
  }

  private async removeToolAccessRule(rule: ToolAccessRule) {
    if (!rule.accessRuleId) {
      return;
    }
    const confirmed = await confirmDialog({
      title: 'Delete rule',
      message: `Delete the tool rule for "${rule.toolName}"?`,
      detail:
        'Calls to this tool follow the remaining rules as soon as it is ' +
        'gone. This cannot be undone.',
      confirmLabel: 'Delete rule',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }
    try {
      await deleteAccessRule(rule.accessRuleId);
      showToast(`Deleted the tool rule for ${rule.toolName}.`, 'success');
      await this.loadData();
    } catch (err: any) {
      this._reportError(err, 'Failed to delete tool rule');
    }
  }

  private primaryModelIOAction(rule: ModelIORule): string {
    return rule.conditions?.[0]?.action || 'allow';
  }

  private async handleFileUpload(event: Event) {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;

    await this.previewPolicyFile(file);
    input.value = '';
  }

  private async previewPolicyFile(file: File) {
    this._pendingFile = file;
    this._isUploading = true;

    try {
      // Get diff preview
      const formData = new FormData();
      formData.append('file', file);

      const response = await fetchWithAuth(REST_API_PREFIX + '/policies/diff', {
        method: 'POST',
        body: formData,
      });

      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.detail?.message || 'Failed to preview policy');
      }

      // The endpoint answers with a flat change list; the dialog renders
      // added, removed and modified sections.
      this._diffResult = normalizePolicyDiff(await response.json());
      this._showDiffDialog = true;
    } catch (err: any) {
      this._reportError(err, 'Failed to preview policy file');
      this._pendingYamlSave = false;
      this._pendingSensitiveSave = false;
    } finally {
      this._isUploading = false;
    }
  }

  private _cancelDiffPreview = () => {
    this._pendingSensitiveSave = false;
    this._showDiffDialog = false;
    this._pendingFile = null;
    this._diffResult = null;
    this._pendingYamlSave = false;
  };

  private async applyPolicyFile() {
    if (!this._pendingFile) return;

    this._isUploading = true;

    try {
      const formData = new FormData();
      formData.append('file', this._pendingFile);

      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/upload',
        {
          method: 'POST',
          body: formData,
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.detail?.message || 'Failed to apply policy');
      }

      const fromYamlEditor = this._pendingYamlSave;
      const fromGenerate = this._showGenerateDialog;
      const fromSensitive = this._pendingSensitiveSave;
      this._pendingYamlSave = false;
      this._pendingSensitiveSave = false;
      this._showDiffDialog = false;
      this._pendingFile = null;
      this._diffResult = null;
      if (fromYamlEditor || fromGenerate) {
        // Resync the editor from the applied export after loadData.
        this._yamlDirty = false;
      }
      if (fromGenerate) {
        this._showGenerateDialog = false;
      }

      await this.loadData();
      if (fromYamlEditor) {
        this._yamlNotice = 'Policy saved and applied.';
      }
      if (fromSensitive) {
        await this.updateComplete;
        this.shadowRoot
          ?.querySelector<SensitiveDataPanel>('sensitive-data-panel')
          ?.reset();
        showToast('Sensitive data settings saved and applied.', 'success');
      }
    } catch (err: any) {
      this._reportError(err, 'Failed to apply policy file');
      if (this._pendingYamlSave) {
        this._yamlNotice = '';
      }
    } finally {
      this._isUploading = false;
    }
  }

  private async exportPolicies() {
    this._isExporting = true;

    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/export?format=yaml'
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(error.detail || 'Failed to export policies');
      }

      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'policies.yaml';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
    } catch (err: any) {
      this._reportError(err, 'Failed to export policies');
    } finally {
      this._isExporting = false;
    }
  }

  // ============================================================================
  // YAML editor (active policy)
  // ============================================================================

  /** Edit the existing YAML document so comments and unrelated blocks survive. */
  private _setDefaults(field: string, value: string | boolean) {
    try {
      const doc = parseDocument(this._yamlDraft);
      if (doc.errors.length || !doc.contents)
        throw new Error('Fix YAML errors before editing defaults.');
      doc.setIn(['defaults', field], value);
      this._yamlDraft = doc.toString();
      this._yamlDirty = true;
      this._yamlErrors = [];
      this._yamlNotice = '';
    } catch {
      this._yamlErrors = [
        {
          path: '$.defaults',
          message: 'Fix YAML errors before editing defaults.',
        },
      ];
    }
  }

  private async _loadRegistry() {
    this._registryLoading = true;
    this._registryError = '';
    try {
      const query = new URLSearchParams({
        page: String(this._registryPage),
        page_size: '50',
      });
      if (this._registryFilter) query.set('state', this._registryFilter);
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/tools/registry?${query}`
      );
      if (!response.ok) throw new Error('Could not load tools seen.');
      this._registryEntries = await response.json();
    } catch (error) {
      this._registryError =
        error instanceof Error ? error.message : 'Could not load tools seen.';
    } finally {
      this._registryLoading = false;
    }
  }

  private async _decideRegistry(id: string, state: 'approved' | 'denied') {
    if (state === 'denied') {
      const entry = this._registryEntries.find((row) => row.id === id);
      if (!entry) return;
      const route = `${entry.server_name || entry.server_label || 'Unknown server'} / ${entry.tool_name}`;
      const confirmed = await confirmDialog({
        title:
          entry.state === 'approved'
            ? 'Deny and revoke tool access?'
            : 'Deny tool access?',
        message: `Deny ${route} for this account? Future calls to this route will be blocked.`,
        confirmLabel:
          entry.state === 'approved' ? 'Deny and revoke' : 'Deny tool',
        variant: 'danger',
      });
      if (!confirmed) return;
    }
    this._registryDeciding = id;
    this._registryError = '';
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/tools/registry/${id}/decision`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ state }),
        }
      );
      if (!response.ok)
        throw new Error('Could not save the tool decision. Refresh and retry.');
      await this._loadRegistry();
    } catch (error) {
      this._registryError =
        error instanceof Error
          ? error.message
          : 'Could not save the tool decision.';
    } finally {
      this._registryDeciding = '';
    }
  }

  private _renderRegistry() {
    return html`<section aria-labelledby="tools-seen-title">
      <h3 id="tools-seen-title">Tools seen</h3>
      <p class="model-io-hint">
        Approving authorizes this MCP tool route for the account when
        approve-once is enabled and no explicit rule matches. Deny revokes that
        authorization.
        <sl-button
          size="small"
          variant="text"
          data-testid="tools-seen-defaults"
          @click=${() => this._showPolicyTab('rules', true)}
          >Configure first-time tool approval</sl-button
        >
      </p>
      <sl-select
        label="State"
        .value=${this._registryFilter}
        @sl-change=${(event: Event) => {
          this._registryFilter = (event.target as HTMLSelectElement).value;
          this._registryPage = 0;
          void this._loadRegistry();
        }}
      >
        <sl-option value="">All</sl-option
        ><sl-option value="pending">Pending</sl-option>
        <sl-option value="approved">Approved</sl-option
        ><sl-option value="denied">Denied</sl-option>
      </sl-select>
      ${this._registryError ? html`<sl-alert variant="danger" open>${this._registryError}</sl-alert>` : nothing}
      <sl-button
        @click=${() => this._loadRegistry()}
        ?loading=${this._registryLoading}
        >Refresh</sl-button
      >
      <div class="table-scroll">
        <table aria-label="Tools seen">
          <thead>
            <tr>
              <th>Server</th>
              <th>Tool</th>
              <th>First seen</th>
              <th>Seen by</th>
              <th>State</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${this._registryEntries.map(
              (entry) =>
                html`<tr>
                  <td>
                    ${entry.server_name || entry.server_label || 'Unknown server'}
                    ${
                      entry.mcp_server_id
                        ? html`<details>
                            <summary>Server ID</summary>
                            <code>${entry.mcp_server_id}</code>
                          </details>`
                        : nothing
                    }
                  </td>
                  <td>${entry.tool_name}</td>
                  <td>${new Date(entry.first_seen_at).toLocaleString()}</td>
                  <td>
                    ${entry.first_seen_agent_name || 'Unknown observer'}
                    ${
                      entry.first_seen_agent_id
                        ? html`<details>
                            <summary>Observer ID</summary>
                            <code>${entry.first_seen_agent_id}</code>
                          </details>`
                        : nothing
                    }
                  </td>
                  <td>${entry.state}</td>
                  <td>
                    ${
                      this._canManagePolicies
                        ? html` <sl-button
                              size="small"
                              aria-label=${`Approve ${entry.tool_name}`}
                              ?disabled=${this._registryDeciding !== '' || entry.state === 'approved'}
                              @click=${() => this._decideRegistry(entry.id, 'approved')}
                              >Approve</sl-button
                            >
                            <sl-button
                              size="small"
                              variant="danger"
                              aria-label=${`Deny ${entry.tool_name}`}
                              ?disabled=${this._registryDeciding !== '' || entry.state === 'denied'}
                              @click=${() => this._decideRegistry(entry.id, 'denied')}
                              >Deny</sl-button
                            >`
                        : nothing
                    }
                  </td>
                </tr>`
            )}
          </tbody>
        </table>
      </div>
      ${!this._registryLoading && !this._registryEntries.length ? html`<p>No tools seen for this filter.</p>` : nothing}
      <sl-button
        ?disabled=${this._registryPage === 0 || this._registryLoading}
        @click=${() => {
          this._registryPage--;
          void this._loadRegistry();
        }}
        >Previous</sl-button
      >
      <span>Page ${this._registryPage + 1}</span>
      <sl-button
        ?disabled=${this._registryEntries.length < 50 || this._registryLoading}
        @click=${() => {
          this._registryPage++;
          void this._loadRegistry();
        }}
        >Next</sl-button
      >
    </section>`;
  }

  private _policyDefaults(yaml: string): Record<string, unknown> | null {
    if (!yaml.trim()) return null;
    try {
      const doc = parseDocument(yaml);
      return doc.errors.length ? null : doc.toJS()?.defaults || {};
    } catch {
      return null;
    }
  }

  private _savedToolFallback(): ToolCoverage {
    const defaults = this._savedDefaults;
    if (!defaults || defaults.require_approval_for_new_tools) return 'default';
    if (defaults.unknown_tools === 'require_approval') {
      return this._approvalPolicies.some(
        (w) => w.name === defaults.default_approval_workflow
      )
        ? 'require_approval'
        : 'deny';
    }
    return defaults.unknown_tools === 'deny' ? 'deny' : 'allow';
  }

  private _renderDefaults() {
    const draft = this._yamlDirty
      ? this._policyDefaults(this._yamlDraft)
      : this._savedDefaults;
    const defaults = draft || {};
    const disabled =
      !draft || this._yamlUnavailable || !this._canManagePolicies;
    const controls = html`<div class="default-controls">
      <p class="model-io-hint">
        Apply to MCP tools when no rule matches. Native tools keep their client
        permission decision.
      </p>
      <sl-select
        label="Unlisted MCP tools"
        data-testid="unknown-tools"
        .value=${defaults.unknown_tools || 'allow'}
        ?disabled=${disabled}
        @sl-change=${(event: Event) => this._setDefaults('unknown_tools', (event.target as HTMLSelectElement).value)}
      >
        <sl-option value="allow">Allow</sl-option>
        <sl-option value="require_approval">Require approval</sl-option>
        <sl-option value="deny">Deny</sl-option>
      </sl-select>
      <sl-switch
        data-testid="approve-once"
        ?disabled=${disabled}
        ?checked=${defaults.require_approval_for_new_tools === true}
        @sl-change=${(event: Event) => this._setDefaults('require_approval_for_new_tools', (event.target as HTMLInputElement).checked)}
      >
        Require approval the first time a tool is seen
      </sl-switch>
      ${
        defaults.unknown_tools === 'require_approval' ||
        defaults.require_approval_for_new_tools
          ? html` <sl-select
              label="Default approval workflow"
              data-testid="defaults-workflow"
              .value=${encodeURIComponent(String(defaults.default_approval_workflow || ''))}
              ?disabled=${disabled}
              @sl-change=${(event: Event) => this._setDefaults('default_approval_workflow', decodeURIComponent((event.target as HTMLSelectElement).value))}
            >
              ${this._approvalPolicies.map((workflow) => html`<sl-option value=${encodeURIComponent(workflow.name)}>${workflow.name}</sl-option>`)}
            </sl-select>`
          : nothing
      }
      <p class="model-io-hint">
        ${this._yamlDirty ? 'Unsaved policy changes.' : 'Changes use the policy YAML draft.'}
        <sl-button
          size="small"
          variant="text"
          data-testid="review-defaults"
          @click=${() => this._showPolicyTab('files')}
          >Review and save in YAML</sl-button
        >
      </p>
    </div>`;
    return html`<details class="policy-defaults" id="policy-defaults">
      <summary>
        Unlisted MCP tools ·
        ${draft ? ruleActionLabel(String(defaults.unknown_tools || 'allow')) : 'Default unavailable'}${defaults.require_approval_for_new_tools ? ' · Approval on first use' : ''}${this._yamlDirty ? ' (draft)' : ''}
      </summary>
      ${controls}
    </details>`;
  }

  /** Navigate to the existing policy editor without replacing its draft. */
  private async _showPolicyTab(
    name: 'rules' | 'files',
    focusDefaults = false
  ): Promise<void> {
    this.shadowRoot
      ?.querySelector<HTMLElement & { show: (panel: string) => void }>(
        'sl-tab-group'
      )
      ?.show(name);
    await this.updateComplete;
    if (focusDefaults) {
      const section =
        this.shadowRoot?.querySelector<HTMLDetailsElement>('#policy-defaults');
      if (section) section.open = true;
      section?.querySelector('summary')?.focus();
      section?.scrollIntoView({ block: 'nearest' });
    }
  }

  private _triggerImport = () => {
    this.shadowRoot
      ?.querySelector<HTMLInputElement>('#policy-file-input')
      ?.click();
  };

  private _onYamlDraftInput(value: string) {
    this._yamlDraft = value;
    this._yamlDirty = true;
    this._yamlErrors = [];
    this._yamlWarnings = [];
    this._yamlNotice = '';
  }

  private _revertYamlDraft = () => {
    this._yamlDraft = this._currentExportYaml;
    this._yamlDirty = false;
    this._yamlErrors = [];
    this._yamlWarnings = [];
    this._yamlNotice = '';
  };

  /**
   * Schema-check the draft without touching the account. Errors are surfaced
   * inline; nothing is applied here.
   */
  private async _validateYamlDraft(): Promise<boolean> {
    this._yamlValidating = true;
    this._yamlNotice = '';
    this._yamlErrors = [];
    this._yamlWarnings = [];

    try {
      const formData = new FormData();
      formData.append(
        'file',
        new File([this._yamlDraft], 'policies.yaml', {
          type: 'application/x-yaml',
        })
      );
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/validate',
        {
          method: 'POST',
          body: formData,
        }
      );

      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        const detail = body?.detail;
        this._yamlErrors = Array.isArray(detail?.errors)
          ? detail.errors.map((item: any) => ({
              path: item.path || '',
              message: item.message || String(item),
            }))
          : [
              {
                path: '',
                message:
                  detail?.message || detail || 'Could not validate this YAML',
              },
            ];
        return false;
      }

      const result = await response.json();
      this._yamlErrors = (result.errors || []).map((item: any) => ({
        path: item.path || '',
        message: item.message || String(item),
      }));
      this._yamlWarnings = result.warnings || [];
      const valid = result.is_valid === true && this._yamlErrors.length === 0;
      if (valid) {
        this._yamlNotice = 'This YAML is valid.';
      }
      return valid;
    } catch (err: any) {
      this._yamlErrors = [
        { path: '', message: err.message || 'Could not validate this YAML' },
      ];
      return false;
    } finally {
      this._yamlValidating = false;
    }
  }

  private _handleValidateClick = () => {
    void this._validateYamlDraft();
  };

  /**
   * Validate first, then show the same diff dialog Import uses. Applying a
   * full policy can drop rules, MCP servers, and workflows, so Save must
   * not upload until the user confirms.
   */
  /** Move focus to the refusal so it is seen and announced. */
  private async _focusYamlErrors() {
    await this.updateComplete;
    const alert = this.shadowRoot?.querySelector<HTMLElement>(
      '[data-testid="policy-yaml-errors"]'
    );
    alert?.scrollIntoView?.({ block: 'nearest' });
    alert?.focus?.();
  }

  private _saveYamlDraft = async () => {
    this._error = null;
    if (!this._yamlDraft.trim()) {
      this._yamlErrors = [
        { path: '', message: 'The policy YAML is empty. Nothing to save.' },
      ];
      await this._focusYamlErrors();
      return;
    }

    const valid = await this._validateYamlDraft();
    if (!valid) {
      await this._focusYamlErrors();
      return;
    }

    this._pendingYamlSave = true;
    await this.previewPolicyFile(
      new File([this._yamlDraft], 'policies.yaml', {
        type: 'application/x-yaml',
      })
    );
  };

  // ============================================================================
  // Version Management API Methods
  // ============================================================================

  private async loadVersions() {
    this._loadingVersions = true;
    try {
      // listPolicyVersions unwraps the {versions, total} payload. Iterating
      // the wrapper is what threw "e is not iterable" inside repeat() and
      // stopped every dialog on this page from rendering.
      this._versions = await listPolicyVersions(50);
    } catch (err: any) {
      this._reportError(err, 'Failed to load versions');
    } finally {
      this._loadingVersions = false;
      this._versionsLoaded = true;
    }
  }

  private async createVersion() {
    this._savingVersion = true;
    try {
      const body: CreateVersionRequest = {};
      if (this._versionForm.description.trim()) {
        body.description = this._versionForm.description.trim();
      }
      if (this._versionForm.tag.trim()) {
        body.tag = this._versionForm.tag.trim();
      }

      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/versions',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to save version'
        );
      }

      this._showSaveVersionDialog = false;
      this._versionForm = { description: '', tag: '' };
      await this.loadVersions();
    } catch (err: any) {
      this._reportError(err, 'Failed to save version');
    } finally {
      this._savingVersion = false;
    }
  }

  private async rollbackToVersion(versionId: string, previewOnly: boolean) {
    if (previewOnly) {
      this._rollingBack = true;
    }
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/policies/versions/${versionId}/rollback`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ preview_only: previewOnly }),
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to rollback'
        );
      }

      // The endpoint answers {success, diff, error}; the dialog reads a
      // grouped diff under `changes`.
      const result = normalizePolicyRollback(await response.json());

      if (previewOnly) {
        this._rollbackPreview = result;
        this._showRollbackDialog = true;
      } else if (!result.success) {
        throw new Error(result.error || 'Failed to rollback to version');
      } else {
        this._showRollbackDialog = false;
        this._rollbackPreview = null;
        this._versionToRollback = null;
        // Refresh everything after successful rollback
        await Promise.all([this.loadData(), this.loadVersions()]);
      }
    } catch (err: any) {
      this._reportError(err, 'Failed to rollback to version');
    } finally {
      this._rollingBack = false;
    }
  }

  private async tagVersion(versionId: string, tag: string) {
    this._taggingVersion = true;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/policies/versions/${versionId}/tag`,
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ tag: tag.trim() || null }),
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to update tag'
        );
      }

      this._showTagDialog = false;
      this._versionToTag = null;
      this._tagForm = { tag: '' };
      await this.loadVersions();
    } catch (err: any) {
      this._reportError(err, 'Failed to update tag');
    } finally {
      this._taggingVersion = false;
    }
  }

  private async deleteVersion(version: PolicyVersion) {
    const label = `version ${version.version_number}${
      version.tag ? ` (${version.tag})` : ''
    }`;
    const confirmed = await confirmDialog({
      title: 'Delete version',
      message: `Delete ${label}?`,
      detail:
        'The snapshot is removed for good. The active policy is not changed.',
      confirmLabel: 'Delete version',
      variant: 'danger',
    });
    if (!confirmed) {
      return;
    }

    this._deletingVersion = true;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/policies/versions/${version.id}`,
        { method: 'DELETE' }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to delete version'
        );
      }

      showToast(`Deleted ${label}.`, 'success');
      await this.loadVersions();
    } catch (err: any) {
      this._reportError(err, 'Failed to delete version');
    } finally {
      this._deletingVersion = false;
    }
  }

  private async pruneVersions() {
    this._pruningVersions = true;
    try {
      // The endpoint reads older_than_days and keep_count. The old names were
      // dropped silently, so pruning always ran with the server defaults.
      const body: PruneOptions = {
        older_than_days: this._pruneForm.keepDays,
        keep_tagged: this._pruneForm.keepTagged,
        keep_count: this._pruneForm.minVersionsToKeep,
      };

      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/versions/prune',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      );

      if (!response.ok) {
        const error = await response.json();
        throw new Error(
          error.detail?.message || error.detail || 'Failed to prune versions'
        );
      }

      const result: PruneResponse = await response.json();
      this._showPruneDialog = false;

      const deleted = Number(result?.deleted_count ?? 0);
      showToast(
        deleted === 1
          ? 'Pruned 1 old version.'
          : `Pruned ${deleted} old versions.`,
        'success'
      );

      await this.loadVersions();
    } catch (err: any) {
      this._reportError(err, 'Failed to prune versions');
    } finally {
      this._pruningVersions = false;
    }
  }

  private toggleVersionExpanded(versionId: string) {
    const newExpanded = new Set(this._expandedVersions);
    if (newExpanded.has(versionId)) {
      newExpanded.delete(versionId);
    } else {
      newExpanded.add(versionId);
    }
    this._expandedVersions = newExpanded;
  }

  private openTagDialog(version: PolicyVersion) {
    this._versionToTag = version;
    this._tagForm = { tag: version.tag || '' };
    this._showTagDialog = true;
  }

  private openRollbackPreview(version: PolicyVersion, confirmRollback = true) {
    this._rollbackConfirmVisible = confirmRollback;
    this._versionToRollback = version;
    this.rollbackToVersion(version.id, true);
  }

  private formatVersionDate(dateStr: string | null): string {
    // A missing or unparseable timestamp used to render "Invalid Date".
    if (!dateStr) {
      return 'Unknown date';
    }
    const date = parseUTCDate(dateStr);
    if (Number.isNaN(date.getTime())) {
      return 'Unknown date';
    }
    return date.toLocaleDateString(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  private unifiedRules() {
    const toolRules = this._toolAccessRules
      .filter(
        (rule) =>
          Boolean(rule.configId) ||
          rule.action !== 'allow' ||
          Boolean(rule.condition)
      )
      .map((rule) => ({
        key: `tool:${rule.toolValue}:${rule.accessRuleId || 'config'}`,
        kind: 'tools' as const,
        target: `tool:${rule.toolName}`,
        id: rule.toolName,
        condition: rule.condition || 'true',
        action: rule.action,
        detectors: [] as string[],
        enabled: rule.isEnabled,
        toolRule: rule,
        modelRule: null as ModelIORule | null,
      }));
    const modelRules = this._modelIORules.map((rule) => ({
      key: `model:${rule.id}`,
      kind: rule.target as 'model.request' | 'model.response',
      target: rule.target,
      id: rule.id,
      condition: rule.conditions?.[0]?.expression || 'true',
      action: this.primaryModelIOAction(rule),
      detectors: [
        rule.detectors?.pii ? 'PII' : '',
        rule.detectors?.injection ? 'Injection' : '',
        rule.detectors?.moderation ? 'Moderation' : '',
        rule.detectors?.classifier
          ? `Classifier ${rule.detectors.classifier.name}`
          : '',
      ].filter(Boolean),
      enabled: rule.enabled !== false,
      toolRule: null,
      modelRule: rule,
    }));
    const all = [...toolRules, ...modelRules];
    if (this._ruleFilter === 'all') {
      return all;
    }
    if (this._ruleFilter === 'tools') {
      return all.filter((rule) => rule.kind === 'tools');
    }
    return all.filter((rule) => rule.kind === this._ruleFilter);
  }

  /**
   * The per-card actions, folded into one row menu.
   *
   * Twelve rule cards used to mean twelve Delete buttons on screen. The menu
   * keeps the card quiet and puts the destructive action last, behind a
   * divider, as DESIGN.md asks.
   */
  private renderRuleMenu(rule: {
    enabled: boolean;
    modelRule: ModelIORule | null;
    toolRule: ToolAccessRule | null;
  }) {
    const isModel = Boolean(rule.modelRule);
    const isTool = Boolean(rule.toolRule?.accessRuleId);
    if (
      !(isModel ? this._canManagePolicies : this._canManageTools) ||
      (!isModel && !isTool)
    ) {
      return '';
    }
    const toggle = () => {
      if (rule.modelRule) {
        this.toggleModelIOEnabled(rule.modelRule);
      } else if (rule.toolRule) {
        this.toggleToolAccessRule(rule.toolRule);
      }
    };
    const remove = () => {
      if (rule.modelRule) {
        this.removeModelIORule(rule.modelRule);
      } else if (rule.toolRule) {
        this.removeToolAccessRule(rule.toolRule);
      }
    };
    return html`
      <div class="rule-menu" @click=${(e: Event) => e.stopPropagation()}>
        <sl-dropdown hoist>
          <sl-icon-button
            slot="trigger"
            name="three-dots-vertical"
            label="Rule actions"
          ></sl-icon-button>
          <sl-menu>
            <sl-menu-item
              @click=${() =>
                rule.modelRule
                  ? this.openModelIODialog(rule.modelRule)
                  : this.openModelIODialog({ toolRule: rule.toolRule! })}
            >
              <sl-icon slot="prefix" name="pencil"></sl-icon>
              Edit
            </sl-menu-item>
            <sl-menu-item @click=${toggle}>
              <sl-icon
                slot="prefix"
                name=${rule.enabled ? 'pause' : 'play'}
              ></sl-icon>
              ${rule.enabled ? 'Disable' : 'Enable'}
            </sl-menu-item>
            <sl-divider></sl-divider>
            <sl-menu-item class="menu-danger" @click=${remove}>
              <sl-icon slot="prefix" name="trash"></sl-icon>
              Delete
            </sl-menu-item>
          </sl-menu>
        </sl-dropdown>
      </div>
    `;
  }

  /** The rules the search and the decision filter leave. */
  private filteredRules<
    T extends {
      id: string;
      target: string;
      condition: string;
      action: string;
      toolRule: ToolAccessRule | null;
    },
  >(rules: T[]): T[] {
    const query = this._ruleQuery.trim().toLowerCase();
    return rules.filter((rule) => {
      const tool = rule.toolRule;
      return (
        (!this._ruleDecision || rule.action === this._ruleDecision) &&
        (!query ||
          [
            rule.id,
            rule.target,
            rule.condition,
            tool?.sourceName,
            tool?.accessRule?.description,
          ].some((text) => text?.toLowerCase().includes(query)))
      );
    });
  }

  private _coverageLabel(group: ServerCoverage): string {
    const counts = group.counts;
    return [
      `${group.total} ${group.total === 1 ? 'tool' : 'tools'}`,
      `${counts.require_approval} require approval`,
      `${counts.allow} allowed`,
      `${counts.deny} denied`,
      counts.conditional && `${counts.conditional} conditional`,
      counts.disabled && `${counts.disabled} disabled`,
      counts.unavailable && `${counts.unavailable} unavailable`,
      counts.default && `${counts.default} follow default`,
    ]
      .filter(Boolean)
      .join(' · ');
  }

  private _setServerLocation(server: string): void {
    const url = new URL(location.href);
    url.searchParams.delete('rule');
    url.searchParams.delete('tool');
    if (server) url.searchParams.set('server', server);
    else url.searchParams.delete('server');
    history.replaceState(history.state, '', url);
  }

  private async _selectRuleServer(server: string): Promise<void> {
    const previous = this._ruleServer;
    this._ruleServer = server;
    this._setServerLocation(server);
    this._rulePage = 0;
    await this.updateComplete;
    const selector = server
      ? '[data-testid="all-servers"]'
      : `[data-server="${CSS.escape(previous)}"]`;
    this.shadowRoot?.querySelector<HTMLElement>(selector)?.focus();
  }

  private _serverRow(id: string, name: string, counts: string) {
    return html`<button
      type="button"
      class="server-row"
      data-server=${id}
      @click=${() => this._selectRuleServer(id)}
    >
      <strong>${name}</strong><span class="coverage-counts">${counts}</span>
      <sl-icon name="chevron-right" aria-hidden="true"></sl-icon>
    </button>`;
  }

  private renderRulesTab() {
    const groups = serverCoverage(this._tools, this._savedToolFallback());
    const all = this.unifiedRules();
    const groupOf = (rule: (typeof all)[number]) =>
      rule.toolRule?.source === 'mcp' &&
      groups.has(rule.toolRule.sourceId || '')
        ? rule.toolRule.sourceId
        : 'other';
    const selected = this._ruleServer;
    const group = groups.get(selected);
    const inGroup = selected
      ? all.filter((rule) => groupOf(rule) === selected)
      : all;
    const rules = this.filteredRules(inGroup);
    const searching = Boolean(this._ruleQuery.trim() || this._ruleDecision);
    const scope = selected ? group?.name || 'Other rules' : 'All servers';
    const browse =
      groups.size > 0 &&
      !selected &&
      !searching &&
      (this._ruleFilter === 'all' || this._ruleFilter === 'tools');
    const others = browse
      ? all.filter((rule) => groupOf(rule) === 'other').length
      : 0;
    return html`
      ${guard(
        [
          this._yamlDraft,
          this._yamlUnavailable,
          this._canManagePolicies,
          this._approvalPolicies,
        ],
        () => this._renderDefaults()
      )}
      <div class="rule-search-row">
        <sl-input
          data-testid="rule-search"
          size="small"
          clearable
          placeholder="Search rules, tools or servers"
          label="Search rules"
          class="rule-search"
          .value=${this._ruleQuery}
          @sl-input=${(event: Event) => {
            this._ruleQuery = (event.target as HTMLInputElement).value;
            this._rulePage = 0;
          }}
        >
          <sl-icon name="search" slot="prefix"></sl-icon>
        </sl-input>
        <sl-select
          data-testid="rule-decision"
          size="small"
          clearable
          placeholder="Any rule decision"
          label="Decision"
          class="rule-decision"
          .value=${this._ruleDecision}
          @sl-change=${(event: Event) => {
            this._ruleDecision = (event.target as HTMLSelectElement).value;
            this._rulePage = 0;
          }}
        >
          ${['allow', 'deny', 'require_approval', 'notify', 'redact'].map(
            (action) =>
              html`<sl-option value=${action}
                >${ruleActionLabel(action)}</sl-option
              >`
          )}
        </sl-select>
      </div>
      <div class="rule-filters">
        ${(['all', 'tools', 'model.request', 'model.response'] as const).map(
          (filter) => html`
            <sl-button
              size="small"
              variant=${this._ruleFilter === filter ? 'primary' : 'default'}
              aria-pressed=${this._ruleFilter === filter ? 'true' : 'false'}
              @click=${() => {
                this._ruleFilter = filter;
                this._ruleServer = '';
                this._setServerLocation('');
                this._rulePage = 0;
              }}
            >
              ${
                filter === 'all'
                  ? 'All'
                  : filter === 'tools'
                    ? 'Tools'
                    : filter === 'model.request'
                      ? 'Model input'
                      : 'Model output'
              }
            </sl-button>
          `
        )}
      </div>
      ${searching ? html`<p class="coverage-counts rule-results" aria-live="polite">${scope} · ${rules.length} of ${inGroup.length} rules</p>` : nothing}
      <details
        class="condition-reference model-io-hint"
        ?hidden=${this._ruleFilter === 'tools' || selected || browse}
      >
        <summary>Model condition attributes</summary>
        <p data-testid="condition-attributes">
          Condition attributes:
          <code>pii.found</code>, <code>pii.types_found</code>,
          <code>injection.score</code>, <code>moderation.flagged</code>,
          <code>model.id</code> (Preloop model UUID),
          <code>model.name</code> (provider model identifier),
          <code>session.id</code>.
        </p>
      </details>
      ${
        selected
          ? html`
              <sl-button
                size="small"
                variant="text"
                data-testid="all-servers"
                @click=${() => this._selectRuleServer('')}
                >← All servers</sl-button
              >
              <h3 class="source-heading">${group?.name || 'Other rules'}</h3>
              ${group ? html`<p class="coverage-counts">${this._coverageLabel(group)}</p>` : nothing}
            `
          : nothing
      }
      ${
        browse
          ? html`
              <h3 class="source-heading">Tool coverage by server</h3>
              <p class="coverage-counts">
                ${all.length} ${all.length === 1 ? 'rule' : 'rules'} ·
                Account-wide settings include the saved default for unmatched
                calls.
              </p>
              ${Array.from(groups.values())
                .sort(
                  (a, b) => b.total - a.total || a.name.localeCompare(b.name)
                )
                .map((server) =>
                  this._serverRow(
                    server.id,
                    server.name,
                    this._coverageLabel(server)
                  )
                )}
              ${others ? this._serverRow('other', 'Other rules', `${others} rules`) : nothing}
            `
          : nothing
      }
      ${
        !browse && rules.length === 0
          ? html`
              <table-state
                kind=${searching || selected || this._ruleFilter !== 'all' ? 'no-results' : 'empty'}
                icon="shield-lock"
                heading=${
                  searching
                    ? 'No matching rules'
                    : selected
                      ? 'No rules configured here'
                      : this._ruleFilter === 'all'
                        ? 'No rules yet'
                        : 'No rules of this kind'
                }
                message=${
                  searching
                    ? 'Try another search or decision.'
                    : 'Unlisted MCP tools follow the defaults above.'
                }
              ></table-state>
            `
          : nothing
      }
      ${
        !browse && rules.length > 0
          ? html`
              ${
                searching
                  ? nothing
                  : html`<p class="coverage-counts" aria-live="polite">
                      ${rules.length} of ${inGroup.length} rules
                    </p>`
              }
              <div class="access-rules-list">
                ${repeat(
                  this.rulesOnPage(rules),
                  (rule) => rule.key,
                  (rule) => html`
                    <div
                      class="access-rule-card ${rule.enabled ? '' : 'is-disabled'}"
                      data-rule-id=${rule.id}
                      @click=${() =>
                        rule.modelRule
                          ? this.openModelIODialog(rule.modelRule)
                          : rule.toolRule
                            ? this.openModelIODialog({
                                toolRule: rule.toolRule,
                              })
                            : this.openModelIODialog()}
                    >
                      <div class="access-rule-header">
                        <div class="access-rule-info">
                          <div class="access-rule-name">${rule.id}</div>
                          <div class="access-rule-source">
                            ${rule.toolRule?.sourceName || rule.target}
                          </div>
                          ${
                            rule.toolRule?.missingTool
                              ? html`<div>
                                  Rule for a tool that no longer
                                  exists${rule.toolRule.managedAgentName ? ' · ' + rule.toolRule.managedAgentName : ''}
                                </div>`
                              : nothing
                          }
                        </div>
                        <div class="access-rule-actions">
                          <!-- A decision is a state, so a tint (DESIGN.md
                               "Chips"); enabled is the default and says
                               nothing, a disabled rule says so. -->
                          <sl-badge
                            class="chip"
                            pill
                            variant=${ruleActionMeta(rule.action).variant}
                            data-action=${rule.action}
                          >
                            ${ruleActionLabel(rule.action)}
                          </sl-badge>
                          ${rule.detectors.map(
                            (chip) =>
                              html`<sl-badge class="chip" pill variant="neutral"
                                >${chip}</sl-badge
                              >`
                          )}
                          ${
                            rule.enabled
                              ? nothing
                              : html`<sl-badge
                                  class="chip"
                                  pill
                                  variant="neutral"
                                  >Disabled</sl-badge
                                >`
                          }
                          ${this.renderRuleMenu(rule)}
                        </div>
                      </div>
                      ${rule.toolRule?.accessRule?.description ? html`<div class="access-rule-source">${rule.toolRule.accessRule.description}</div>` : nothing}
                      ${this._renderRuleWorkflow(
                        rule.key,
                        rule.action,
                        rule.toolRule?.workflowId,
                        rule.modelRule?.approval_workflow
                      )}
                      ${
                        rule.condition && rule.condition !== 'true'
                          ? html`<div class="access-rule-details">
                              <code
                                class="rule-condition"
                                title=${rule.condition}
                                >${rule.condition}</code
                              ><sl-copy-button
                                .value=${rule.condition}
                                @click=${(event: Event) => event.stopPropagation()}
                              ></sl-copy-button>
                            </div>`
                          : nothing
                      }
                    </div>
                  `
                )}
              </div>
              <table-pagination
                class="rules-pager"
                page-index=${this.rulePageOf(rules.length)}
                page-size=${this._rulePageSize}
                .pageSizes=${[10, 25, 50]}
                .total=${rules.length}
                page-rows=${this.rulesOnPage(rules).length}
                noun="rules"
                @page-change=${(event: CustomEvent<{ pageIndex: number }>) =>
                  (this._rulePage = event.detail.pageIndex)}
                @page-size-change=${(
                  event: CustomEvent<{ pageSize: number }>
                ) => {
                  this._rulePageSize = event.detail.pageSize;
                  this._rulePage = 0;
                }}
              ></table-pagination>
            `
          : nothing
      }
    `;
  }

  /** The page shown: a page past the end (rules deleted) is the last one. */
  private rulePageOf(count: number): number {
    const last = Math.max(0, Math.ceil(count / this._rulePageSize) - 1);
    return Math.min(this._rulePage, last);
  }

  /** The rule cards of the current page. */
  private rulesOnPage<T>(rules: T[]): T[] {
    const size = this._rulePageSize;
    const page = this.rulePageOf(rules.length);
    return rules.slice(page * size, page * size + size);
  }

  private _renderRuleWorkflow(
    key: string,
    action: string,
    id?: string | null,
    name?: string | null
  ) {
    const workflow = this._approvalPolicies.find((item) =>
      id
        ? item.id === id
        : name
          ? item.name === name
          : action === 'require_approval' && item.is_default
    );
    if (!workflow) return nothing;
    if (action !== 'require_approval') {
      return html`<a
        href=${this._workflowEditorHref(workflow)}
        @click=${(event: Event) => event.stopPropagation()}
        >${workflow.name}</a
      >`;
    }
    const expanded = this._expandedWorkflowRule === key;
    return html`<details
      class="workflow-details"
      ?open=${expanded}
      @click=${(event: Event) => event.stopPropagation()}
      @toggle=${(event: Event) => {
        if ((event.currentTarget as HTMLDetailsElement).open) {
          this._expandedWorkflowRule = key;
        } else if (this._expandedWorkflowRule === key) {
          this._expandedWorkflowRule = '';
        }
      }}
    >
      <summary>
        Who decides? ·
        ${workflow.name}${
          workflow.timeout_seconds
            ? ` · ${formatCallDuration(workflow.timeout_seconds * 1000)} workflow window`
            : ''
        }
      </summary>
      ${
        expanded
          ? html`<approval-readiness
              workflowPreview
              .workflowId=${workflow.id}
            ></approval-readiness>`
          : nothing
      }
      <a href=${this._workflowEditorHref(workflow)}> Edit workflow </a>
    </details>`;
  }

  private _workflowEditorHref(workflow?: ApprovalWorkflow): string {
    return workflow
      ? `/console/tools?tab=workflows&edit_workflow=${encodeURIComponent(workflow.id)}`
      : '/console/tools?tab=workflows';
  }

  private _chooseTarget(target: RuleTarget) {
    if (
      this._editingModelIOId ||
      this._editingAccessRule ||
      this._approvalTool ||
      this._savingModelIO
    )
      return;
    const tool = target === 'tool';
    if (tool ? !this._canManageTools : !this._canManagePolicies) return;
    this._switchNotice = this._targetChosen
      ? 'Target changed. The previous condition, detectors and workflow were cleared.'
      : '';
    this._targetChosen = true;
    this._scope = '';
    this._comparison = { field: '', operator: '==', value: '' };
    this._customExpression = false;
    this._modelIOForm = this._emptyModelIOForm();
    this._patchModelIOForm({
      ruleType: tool ? 'tool' : 'model',
      target: tool ? 'model.request' : target,
      expression: '',
      presetId: '',
      detectPii: false,
      conditionMode: 'custom',
      id: tool ? '' : this._suggestId('deny-' + target.replace('.', '-')),
    });
    void this.updateComplete.then(() => {
      if (this._showModelIODialog)
        performance.measure('preloop.policy.editable-target', {
          start: this._editorOpened,
        });
    });
  }

  private _suggestId(base: string) {
    let candidate = base;
    for (
      let n = 2;
      this._modelIORules.some((rule) => rule.id === candidate);
      n++
    )
      candidate = `${base}-${n}`;
    return candidate;
  }

  private _chooseScope(scope: Scope) {
    if (this._savingModelIO || scope === this._scope) return;
    this._scope = scope;
    if (this._modelIOForm.ruleType === 'tool') {
      this._patchModelIOForm({
        toolExpression:
          scope === 'every'
            ? ''
            : this._argumentConditions.length
              ? this._selectedArgumentExpression()
              : this._customExpression
                ? ''
                : comparisonExpression(this._comparison),
      });
    } else {
      this._patchModelIOForm({
        expression: scope === 'every' ? 'true' : '',
        conditionMode: 'custom',
        conditionType: 'auto',
        presetId: '',
      });
    }
  }

  private get _selectedTool() {
    return (
      this._approvalTool ??
      this._tools.find((t) => toolOptionValue(t) === this._modelIOForm.toolName)
    );
  }

  private _ruleProblem(): string {
    const form = this._modelIOForm;
    if (!this._targetChosen)
      return 'Choose a tool call, model request or model response.';
    const tool = form.ruleType === 'tool';
    if (tool ? !this._canManageTools : !this._canManagePolicies)
      return 'You do not have permission to manage this rule.';
    if (tool && !this._selectedTool) return 'Choose a tool and server.';
    if (!tool) {
      if (!form.id.trim()) return 'Rule id is required.';
      if (
        !this._editingModelIOId &&
        this._modelIORules.some((rule) => rule.id === form.id.trim())
      )
        return 'This ID already exists. Choose another ID or edit the existing rule.';
      if (form.detectClassifier && !form.classifierName)
        return 'Pick the classifier this rule runs, or turn the Classifier detector off.';
      if (
        (form.action === 'redact' ||
          form.extraConditions.some((c) => c.action === 'redact')) &&
        form.detectClassifier &&
        !form.redactUpstream
      )
        return 'Classifier redaction requires rewriting flagged segments upstream.';
    }
    if (!this._scope) return 'Choose which calls this rule applies to.';
    if (
      this._scope === 'every' &&
      tool &&
      form.toolExpression.trim() &&
      !isEveryCall(form.toolExpression)
    )
      return 'Review the condition before saving.';
    if (this._scope === 'matching') {
      if (
        tool &&
        this._argumentConditions.some(
          (item) =>
            item.selected && item.operator !== 'equals' && !item.match.length
        )
      )
        return 'Enter text for each selected string match.';
      const expression = tool ? form.toolExpression : form.expression;
      if (!expression.trim())
        return 'A matching rule needs a condition. Choose Every call to remove this limit.';
      if (
        !tool &&
        form.conditionType === 'simple' &&
        conditionTypeFor(expression) === 'cel'
      )
        return 'Choose CEL or automatic detection for this expression.';
      const problem = expressionError(expression);
      if (problem) return problem;
    }
    if (
      form.action === 'require_approval' &&
      !form.approvalWorkflow &&
      !this._approvalPolicies.some((p) => p.is_default)
    )
      return 'Choose an approval workflow.';
    return '';
  }

  private _reviewRule() {
    const f = this._modelIOForm;
    const tool = this._selectedTool;
    const workflow =
      f.approvalWorkflow ||
      this._approvalPolicies.find((w) => w.is_default)?.name;
    if (f.ruleType === 'tool' && tool)
      return reviewToolRule(
        f.action,
        tool.name,
        tool.managed_agent_name || tool.source_name || tool.source,
        f.toolExpression,
        workflow
      );
    return reviewModelRule(this.buildModelIORuleFromForm(), 0, workflow);
  }

  private _sampleRule() {
    if (!this._features.policy_simulation || this._ruleProblem())
      return nothing;
    const f = this._modelIOForm;
    const tool = this._selectedTool;
    return html`<details>
      <summary>Test a sample without enforcing this rule</summary>
      ${
        f.ruleType === 'tool' && tool
          ? html` ${this._approvalRulePosition ? html`<p>Preview appends the draft. Saving places it before the original approval rule.</p>` : nothing}
              <policy-simulator
                .toolName=${tool.name}
                .server=${tool.source === 'mcp' ? tool.source_name : 'builtin'}
                .draftRuleId=${this._editingAccessRule?.id}
                .draftRule=${{ action: f.action, condition_expression: f.toolExpression.trim() || null, condition_type: this._toolConditionType(), is_enabled: f.enabled }}
              ></policy-simulator>`
          : html`<policy-simulator
              .draftModel=${this.buildModelIORuleFromForm()}
              .policyYaml=${this._currentExportYaml}
            ></policy-simulator>`
      }
    </details>`;
  }

  private _toolConditionType() {
    const rule = this._editingAccessRule;
    return rule &&
      this._modelIOForm.toolExpression === (rule.condition_expression ?? '')
      ? rule.condition_type
      : conditionTypeFor(this._modelIOForm.toolExpression);
  }

  private renderModelIODialog() {
    const form = this._modelIOForm;
    const workflow = this._approvalPolicies.find(
      (item) => item.name === form.approvalWorkflow
    );
    const isTool = form.ruleType === 'tool';
    const warnings = this._modelIOFormWarnings();
    const problem = this._ruleProblem();
    const locked = Boolean(
      this._approvalTool ||
      this._editingAccessRule ||
      this._editingModelIOId ||
      this._savingModelIO
    );
    const target = this._targetChosen ? (isTool ? 'tool' : form.target) : '';
    const tool = this._selectedTool;
    const existing =
      isTool && tool
        ? this._toolAccessRules.filter((r) => r.toolValue === form.toolName)
        : [];
    return html`
      <sl-dialog
        class="rule-dialog ${this._targetChosen && (!isTool || this._customExpression) ? 'complex' : ''}"
        label=${
          this._editingModelIOId || this._editingAccessRule
            ? 'Edit rule'
            : 'Add rule'
        }
        data-testid="rule-dialog"
        ?open=${this._showModelIODialog}
        @sl-request-close=${this._handleModelIORequestClose}
      >
        <div ?inert=${this._savingModelIO}>
          <div class="form-group" data-testid="rule-target">
            <sl-radio-group
              label="1. Target"
              data-testid="rule-type"
              .value=${target}
              @sl-change=${(e: CustomEvent) => this._chooseTarget((e.target as HTMLInputElement).value as RuleTarget)}
            >
              <sl-radio
                value="tool"
                ?disabled=${locked || !this._canManageTools}
                >Tool call</sl-radio
              >
              <sl-radio
                value="model.request"
                ?disabled=${locked || !this._canManagePolicies}
                >Model request</sl-radio
              >
              <sl-radio
                value="model.response"
                ?disabled=${locked || !this._canManagePolicies}
                >Model response</sl-radio
              >
            </sl-radio-group>
            ${!this._canManageTools ? html`<p class="model-io-hint">Tool rules require Manage tools permission.</p>` : nothing}
            ${!this._canManagePolicies ? html`<p class="model-io-hint">Model rules require Manage policies permission.</p>` : nothing}
            ${!locked && this._targetChosen ? html`<p class="model-io-hint">Changing the target resets this draft.</p>` : nothing}
            ${this._switchNotice ? html`<p role="status">${this._switchNotice}</p>` : nothing}
          </div>
          ${
            this._targetChosen
              ? html`
                  ${
                    isTool
                      ? html`
                          <div class="form-group">
                            <label>Tool</label>
                            <sl-select
                              aria-label="Policy tool"
                              ?disabled=${Boolean(this._approvalTool || this._editingAccessRule)}
                              .value=${
                                form.toolName
                                  ? encodeURIComponent(form.toolName)
                                  : ''
                              }
                              @sl-change=${(e: any) => {
                                if (form.toolName) {
                                  this._scope = '';
                                  this._customExpression = false;
                                  this._comparison = {
                                    field: '',
                                    operator: '==',
                                    value: '',
                                  };
                                  this._switchNotice =
                                    'Tool changed. Choose a new scope.';
                                }
                                this._patchModelIOForm({
                                  toolName: decodeURIComponent(e.target.value),
                                  toolExpression: '',
                                });
                              }}
                            >
                              ${this._tools
                                .filter(
                                  (t) =>
                                    !t.missing_tool ||
                                    toolOptionValue(t) === form.toolName
                                )
                                .map(
                                  (tool) =>
                                    html`<sl-option
                                      value=${encodeURIComponent(toolOptionValue(tool))}
                                      >${tool.name}${tool.source === 'mcp' ? ' · ' + tool.source_name : ''}${tool.managed_agent_name ? ' · ' + tool.managed_agent_name : ''}</sl-option
                                    >`
                                )}
                            </sl-select>
                          </div>
                          ${
                            existing.length
                              ? html`<details>
                                  <summary>
                                    Existing decisions (${existing.length})
                                  </summary>
                                  <ul>
                                    ${existing.map((r) => html`<li>${ruleActionLabel(r.action)} ${r.isEnabled ? '' : '(disabled)'} · <code>${r.condition || 'Every call'}</code></li>`)}
                                  </ul>
                                </details>`
                              : nothing
                          }
                        `
                      : html`
                          <p class="model-io-hint">
                            ${form.target === 'model.request' ? 'Check the prompt before it reaches the provider.' : 'Check the completion after the provider replies.'}
                          </p>
                          ${!form.extraConditions.length ? this._renderPresets() : nothing}
                        `
                  }
                  <div class="form-group">
                    <label>2. Decision</label>
                    <sl-select
                      aria-label="Policy action"
                      .value=${form.action}
                      @sl-change=${(e: any) =>
                        this._patchModelIOForm({
                          action: e.target.value,
                          ...(!isTool &&
                          !this._editingModelIOId &&
                          !form.idTouched
                            ? {
                                id: this._suggestId(
                                  `${e.target.value.replace('_', '-')}-${form.target.replace('.', '-')}`
                                ),
                              }
                            : {}),
                          ...(!form.extraConditions.length &&
                          e.target.value !== 'redact'
                            ? { redactUpstream: false }
                            : {}),
                          ...(!form.extraConditions.length &&
                          e.target.value !== 'require_approval'
                            ? { approvalWorkflow: '' }
                            : {}),
                        })}
                    >
                      <sl-option value="allow"
                        >${this._approvalTool ? 'Allow next time' : 'Allow'}</sl-option
                      >
                      <sl-option value="deny">Deny</sl-option>
                      <sl-option value="require_approval"
                        >${this._approvalTool ? 'Always ask' : 'Require approval'}</sl-option
                      >
                      ${
                        isTool
                          ? nothing
                          : html`<sl-option value="notify">Notify</sl-option
                              ><sl-option value="redact">Redact</sl-option>`
                      }
                    </sl-select>
                    ${form.action !== 'notify' ? html`<p class="model-io-hint">${ruleActionMeta(form.action).description}</p>` : nothing}
                    ${
                      !isTool &&
                      form.target === 'model.request' &&
                      (form.action === 'redact' ||
                        form.extraConditions.some((c) => c.action === 'redact'))
                        ? html`<sl-checkbox
                              class="redact-upstream"
                              data-testid="redact-upstream"
                              ?checked=${form.redactUpstream}
                              @sl-change=${(e: any) => this._patchModelIOForm({ redactUpstream: e.target.checked })}
                              >Also rewrite the request sent to the
                              provider</sl-checkbox
                            >
                            <p class="model-io-hint">
                              ${
                                form.detectClassifier
                                  ? 'Required for classifier redaction. Preloop replaces whole flagged segments before sending the request to the provider.'
                                  : 'When off, the provider gets the original prompt. Only stored copies are redacted.'
                              }
                            </p>`
                        : nothing
                    }
                    ${
                      form.action === 'notify'
                        ? html`<p
                            class="model-io-hint"
                            data-testid="notify-hint"
                          >
                            The call goes through unchanged. Each match is
                            recorded with a short excerpt (secrets redacted) and
                            policy owners are told by email, push or the
                            approval workflow's chat channel, at most once an
                            hour per rule and user. Later deny or approval rules
                            still apply.
                          </p>`
                        : nothing
                    }
                  </div>

                  ${
                    form.action === 'require_approval'
                      ? html`
                          <div class="form-group">
                            <label>Approval workflow</label>
                            ${
                              this._approvalPolicies.length === 0
                                ? html`
                                    <p class="model-io-hint">
                                      No approval workflows yet. Create one
                                      before you can require approval.
                                    </p>
                                  `
                                : html`
                                    <sl-select
                                      aria-label="Approval workflow"
                                      placeholder=${this._approvalPolicies.find((w) => w.is_default)?.name || 'Choose a workflow'}
                                      .value=${workflow?.id || ''}
                                      @sl-change=${(event: Event) => {
                                        const id = (
                                          event.target as HTMLSelectElement
                                        ).value;
                                        this._patchModelIOForm({
                                          approvalWorkflow:
                                            this._approvalPolicies.find(
                                              (item) => item.id === id
                                            )?.name || '',
                                        });
                                      }}
                                    >
                                      ${this._approvalPolicies.map(
                                        (policy) =>
                                          html`<sl-option value=${policy.id}
                                            >${policy.name}</sl-option
                                          >`
                                      )}
                                    </sl-select>
                                  `
                            }
                            <sl-button
                              size="small"
                              variant="text"
                              href=${this._workflowEditorHref(workflow)}
                              target="_blank"
                              rel="noopener"
                            >
                              ${workflow ? 'Edit workflow' : 'Manage workflows'}
                              <sl-icon
                                slot="suffix"
                                name="box-arrow-up-right"
                              ></sl-icon>
                            </sl-button>
                          </div>
                        `
                      : ''
                  }
                  <div class="form-group">
                    ${ruleScope(this._scope, (scope) => this._chooseScope(scope), '3. Scope')}
                    ${this._scope === 'every' ? html`<p class="model-io-hint">No condition limits this rule.</p>` : nothing}
                  </div>
                  ${this._scope === 'matching' && isTool ? this._renderToolCondition() : !isTool && this._scope ? this._renderModelCondition() : nothing}
                  ${
                    isTool
                      ? ''
                      : html`
                          <div class="form-group">
                            <sl-input
                              label="Rule ID"
                              aria-label="Policy ID"
                              .value=${form.id}
                              ?disabled=${Boolean(this._editingModelIOId)}
                              @sl-input=${(e: any) => this._patchModelIOForm({ id: e.target.value, idTouched: true })}
                            ></sl-input>
                          </div>
                          <div class="form-group">
                            <label>If a detector times out</label>
                            <sl-select
                              aria-label="Detector timeout behavior"
                              .value=${form.onDetectorTimeout}
                              @sl-change=${(e: any) =>
                                this._patchModelIOForm({
                                  onDetectorTimeout: e.target.value,
                                })}
                            >
                              <sl-option value="deny">
                                Deny the call (fail closed)
                              </sl-option>
                              <sl-option value="allow">
                                Skip this rule and continue
                              </sl-option>
                            </sl-select>
                          </div>
                        `
                  }
                  ${
                    warnings.length > 0
                      ? html`
                          <sl-alert
                            variant="warning"
                            open
                            data-testid="rule-warnings"
                          >
                            <sl-icon
                              slot="icon"
                              name="exclamation-triangle"
                            ></sl-icon>
                            <ul class="yaml-error-list">
                              ${warnings.map((warning) => html`<li>${warning}</li>`)}
                            </ul>
                          </sl-alert>
                        `
                      : ''
                  }
                  ${this._sampleRule()}
                `
              : nothing
          }
          ${
            this._ruleDialogError
              ? html`
                  <sl-alert
                    variant="danger"
                    open
                    data-testid="rule-dialog-error"
                    @sl-after-show=${(e: Event) => (e.currentTarget as HTMLElement).scrollIntoView({ block: 'nearest' })}
                  >
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    ${
                      this._ruleDialogError instanceof DuplicateAccessRuleError
                        ? html`${this._ruleDialogError.message}
                            <a href=${this._ruleDialogError.href}
                              >Open existing rule</a
                            >`
                        : this._ruleDialogError
                    }
                  </sl-alert>
                `
              : ''
          }
        </div>
        <div slot="footer" class="rule-review" aria-live="polite">
          ${problem || this._reviewRule()}
          ${!problem && !form.enabled ? 'This rule is disabled.' : ''}
        </div>
        <sl-button
          slot="footer"
          ?disabled=${this._savingModelIO}
          @click=${this.closeModelIODialog}
        >
          Cancel
        </sl-button>
        <sl-button
          slot="footer"
          variant="primary"
          ?loading=${this._savingModelIO}
          ?disabled=${Boolean(problem) || this._savingModelIO}
          @click=${() => this.saveModelIORule()}
        >
          Save
        </sl-button>
      </sl-dialog>
    `;
  }

  private _renderArgument(condition: ArgumentCondition) {
    const refresh = () =>
      this._patchModelIOForm({
        toolExpression: this._selectedArgumentExpression(),
      });
    return html`<div class="call-argument">
      <sl-checkbox
        .checked=${condition.selected}
        @sl-change=${(event: Event) => {
          condition.selected = (event.target as HTMLInputElement).checked;
          refresh();
        }}
        ><code>${condition.name}</code></sl-checkbox
      >
      ${
        condition.long
          ? html`<details>
              <summary>
                <code
                  >${condition.literal.slice(0, ARGUMENT_PREVIEW_LENGTH)}…</code
                >
                <span>Full value</span>
              </summary>
              <pre>${condition.text ?? condition.literal}</pre>
            </details>`
          : html`<code>${condition.literal}</code>`
      }
      ${
        condition.long && condition.text !== null && condition.selected
          ? html`<sl-select
                size="small"
                label="Match"
                .value=${condition.operator}
                @sl-change=${(event: Event) => {
                  condition.operator = (event.target as HTMLSelectElement)
                    .value as ArgumentCondition['operator'];
                  refresh();
                }}
              >
                <sl-option value="equals">Equals</sl-option>
                <sl-option value="startsWith">Starts with</sl-option>
                <sl-option value="contains">Contains</sl-option>
              </sl-select>
              ${
                condition.operator !== 'equals'
                  ? html`<sl-textarea
                      label="Text to match"
                      rows="2"
                      .value=${condition.match}
                      @sl-input=${(event: Event) => {
                        condition.match = (
                          event.target as HTMLTextAreaElement
                        ).value;
                        refresh();
                      }}
                    ></sl-textarea>`
                  : nothing
              }`
          : nothing
      }
    </div>`;
  }

  private _updateComparison(patch: Partial<Comparison>) {
    this._comparison = { ...this._comparison, ...patch };
    this._patchModelIOForm({
      toolExpression: comparisonExpression(this._comparison),
    });
  }

  private _renderPresets() {
    const form = this._modelIOForm;
    return html`<details open class="form-group">
      <summary>Start from a preset</summary>
      <p class="model-io-hint">
        A preset replaces the decision, detectors and condition.
      </p>
      <div class="preset-list" data-testid="rule-presets">
        ${MODEL_IO_PRESETS.filter((p) => p.target === form.target).map(
          (preset) => {
            const selected =
              form.conditionMode === 'preset' &&
              form.presetId === preset.id &&
              form.action === preset.action &&
              form.detectPii === preset.detectPii &&
              form.detectInjection === preset.detectInjection &&
              form.detectModeration === preset.detectModeration &&
              !form.detectClassifier;
            return html`<button
              type="button"
              class="preset-card ${selected ? 'selected' : ''}"
              aria-pressed=${String(selected)}
              data-preset=${preset.id}
              @click=${() => this._applyPreset(preset.id)}
            >
              <span class="preset-label"
                >${selected ? '✓ ' : ''}${preset.label}</span
              >
              <span class="preset-summary">${preset.summary}</span>
            </button>`;
          }
        )}
      </div>
    </details>`;
  }

  private _renderToolCondition() {
    const form = this._modelIOForm;
    const tool = this._tools.find(
      (item) => toolOptionValue(item) === form.toolName
    );
    return html`
      <div class="form-group">
        <label>When should it fire?</label>
        ${tool?.free_form_code ? html`<p class="model-io-hint code-guidance">${CODE_RULE_GUIDANCE}</p>` : nothing}
        ${
          tool?.free_form_code &&
          tool.source_id &&
          this._showModelIODialog &&
          !this._editingAccessRule &&
          !this._approvalTool
            ? html`<code-rule-presets
                .serverId=${tool.source_id}
                .toolName=${tool.name}
                @code-rules-added=${() => {
                  this.closeModelIODialog();
                  void this.loadData();
                }}
              ></code-rule-presets>`
            : nothing
        }
        ${this._argumentConditions.map((condition) => this._renderArgument(condition))}
        ${
          !this._customExpression && !this._argumentConditions.length
            ? html`
                <div class="comparison">
                  <sl-input
                    label="Argument"
                    placeholder="project"
                    .value=${this._comparison.field}
                    @sl-input=${(e: any) => this._updateComparison({ field: e.target.value })}
                  ></sl-input>
                  <sl-select
                    label="Operator"
                    .value=${this._comparison.operator}
                    @sl-change=${(e: any) => this._updateComparison({ operator: e.target.value })}
                  >
                    <sl-option value="==">equals</sl-option>
                    <sl-option value="!=">does not equal</sl-option>
                    <sl-option value="contains">contains</sl-option>
                  </sl-select>
                  <sl-input
                    label="Text value"
                    placeholder="example"
                    .value=${this._comparison.value}
                    @sl-input=${(e: any) => this._updateComparison({ value: e.target.value })}
                  ></sl-input>
                </div>
                <p class="model-io-hint">
                  Compare a top-level argument with text. Use CEL for numbers,
                  nested fields or multiple checks.
                </p>
                ${form.toolExpression ? html`<code>${form.toolExpression}</code> <sl-copy-button .value=${form.toolExpression}></sl-copy-button>` : nothing}
                <sl-button
                  size="small"
                  variant="text"
                  @click=${() => {
                    this._customExpression = true;
                  }}
                  >Edit expression</sl-button
                >
              `
            : html` <sl-textarea
                  aria-label="Policy expression"
                  label="Condition expression"
                  ?readonly=${Boolean(this._argumentConditions.length)}
                  rows="2"
                  .value=${form.toolExpression}
                  @sl-input=${(e: any) =>
                    this._patchModelIOForm({ toolExpression: e.target.value })}
                ></sl-textarea>
                <details>
                  <summary>Expression examples</summary>
                  <p class="model-io-hint">
                    Simple matches a field, for example
                    <code>session.id != ''</code>. CEL combines checks and calls
                    methods such as
                    <code>args.project.contains("example")</code>.
                  </p>
                </details>`
        }
      </div>
    `;
  }

  /**
   * Model rules have two halves that people routinely conflate: detectors
   * (scanners that produce facts) and the condition (when the rule fires).
   * The form names both and shows how a preset wires them together.
   */
  private _renderModelCondition() {
    const form = this._modelIOForm;
    const usePreset = form.conditionMode === 'preset';
    const detectorState: Record<string, boolean> = {
      pii: form.detectPii,
      injection: form.detectInjection,
      moderation: form.detectModeration,
      classifier: form.detectClassifier,
    };
    const detectorPatch: Record<
      string,
      'detectPii' | 'detectInjection' | 'detectModeration' | 'detectClassifier'
    > = {
      pii: 'detectPii',
      injection: 'detectInjection',
      moderation: 'detectModeration',
      classifier: 'detectClassifier',
    };

    return html`
      ${
        this._scope !== 'matching'
          ? nothing
          : usePreset
            ? html`
                <div class="form-group">
                  <label>Condition</label>
                  <code>${form.expression}</code>
                  <sl-copy-button .value=${form.expression}></sl-copy-button>
                  <sl-button
                    size="small"
                    variant="text"
                    @click=${() => this._setConditionMode('custom')}
                    >Edit expression</sl-button
                  >
                </div>
              `
            : html`
                <div class="form-group">
                  <sl-textarea
                    label="Condition expression"
                    aria-label="Condition expression"
                    rows="2"
                    data-testid="condition-expression"
                    placeholder="pii.found == true"
                    .value=${form.expression}
                    @sl-input=${(e: any) =>
                      this._patchModelIOForm({ expression: e.target.value })}
                  ></sl-textarea>
                  <details>
                    <summary>Examples and expression language</summary>
                    <p class="model-io-hint">
                      Reads detector facts and request attributes, for example
                      <code>injection.score &gt; 0.7</code>,
                      <code>moderation.flagged == true</code>,
                      <code>model.name == 'example-approved-model'</code>, or
                      <code>session.id != ''</code>.
                    </p>
                    <label>Condition language</label>
                    <sl-select
                      aria-label="Condition type"
                      data-testid="condition-type"
                      .value=${form.conditionType}
                      @sl-change=${(e: any) =>
                        this._patchModelIOForm({
                          conditionType: e.target.value,
                        })}
                    >
                      <sl-option value="auto">
                        Detect automatically (recommended)
                      </sl-option>
                      <sl-option value="simple">Simple comparison</sl-option>
                      <sl-option value="cel">CEL expression</sl-option>
                    </sl-select>
                    <p class="model-io-hint">
                      Simple reads comparisons such as
                      <code>pii.found == true</code>. Pick CEL when the
                      expression uses <code>contains(...)</code>,
                      <code>in</code>, indexing, or anything the automatic check
                      reads as simple but the server rejects.
                    </p>
                  </details>
                </div>
              `
      }

      <div class="form-group">
        <label>Detectors</label>
        <p class="model-io-hint">
          Detectors scan the text and produce facts. They never block anything
          on their own: the condition above decides when the rule fires. Turning
          a detector on without referencing it in the condition only costs a
          scan.
        </p>
        <div class="detector-row">
          ${DETECTOR_FACTS.filter(
            (detector) =>
              detector.key !== 'classifier' || form.target === 'model.request'
          ).map(
            (detector) => html`
              <sl-switch
                data-detector=${detector.key}
                ?checked=${detectorState[detector.key]}
                @sl-change=${(e: any) =>
                  this._patchModelIOForm({
                    [detectorPatch[detector.key]]: e.target.checked,
                  } as any)}
                >${detector.label}</sl-switch
              >
            `
          )}
        </div>
        ${
          form.detectClassifier && form.target === 'model.request'
            ? this._renderClassifierPicker()
            : nothing
        }
        <details>
          <summary>Available detector facts</summary>
          <ul class="detector-facts">
            ${DETECTOR_FACTS.map(
              (detector) => html`
                <li>
                  <strong>${detector.label}</strong> produces
                  ${detector.facts.map(
                    (fact, index) =>
                      html`${index > 0 ? ', ' : ''}<code>${fact}</code>`
                  )}
                </li>
              `
            )}
          </ul>
        </details>
        ${
          form.extraConditions.length > 0
            ? html`
                <p class="model-io-hint" data-testid="extra-conditions-hint">
                  This rule keeps ${form.extraConditions.length} more
                  condition${form.extraConditions.length === 1 ? '' : 's'} with
                  their own actions; this form edits only the first one.
                </p>
              `
            : nothing
        }
      </div>
    `;
  }

  /** Classifier names from the active policy's sensitive_data block. */
  private get _classifierNames(): string[] {
    try {
      return blockToForm(readSensitiveData(this._currentExportYaml))
        .classifiers.map((item) => item.name)
        .filter(Boolean);
    } catch {
      return [];
    }
  }

  private _renderClassifierPicker() {
    const form = this._modelIOForm;
    const names = this._classifierNames;
    if (!names.length) {
      return html`<p class="model-io-hint" data-testid="classifier-none">
        No classifier is configured yet. Add one on the Sensitive data tab, then
        pick it here.
      </p>`;
    }
    const value =
      form.classifierName && names.includes(form.classifierName)
        ? form.classifierName
        : '';
    return html`
      <sl-select
        aria-label="Classifier"
        data-testid="classifier-select"
        placeholder="Pick a classifier"
        .value=${value}
        @sl-change=${(e: any) =>
          this._patchModelIOForm({ classifierName: e.target.value })}
      >
        ${names.map(
          (name) => html`<sl-option value=${name}>${name}</sl-option>`
        )}
      </sl-select>
      ${
        form.classifierName && !names.includes(form.classifierName)
          ? html`<p class="model-io-hint" data-testid="classifier-missing">
              This rule names classifier <code>${form.classifierName}</code>,
              which the active policy does not define. The rule fails closed
              until you pick one.
            </p>`
          : nothing
      }
    `;
  }

  private renderPolicyFilesTab() {
    // Load versions once when the tab is first shown. Guard on `_versionsLoaded`
    // (not `_versions.length`) so an empty result does not retrigger the fetch
    // on every render.
    if (!this._versionsLoaded && !this._loadingVersions) {
      this.loadVersions();
    }

    // The shareable baseline is the active version, else the newest one.
    const baseline =
      this._versions.find((version) => version.is_active) ??
      this._versions.reduce<PolicyVersion | null>(
        (best, version) =>
          !best || version.version_number > best.version_number
            ? version
            : best,
        null
      );
    return html`
      <div class="policy-files-container">
        <sl-button
          size="small"
          variant="text"
          @click=${() => this._showPolicyTab('rules', true)}
          >Edit unlisted MCP tool defaults on Rules</sl-button
        >
        <div class="yaml-editor-header">
          ${
            baseline
              ? html`<capability-extension
                  name="resource-access"
                  style="display: contents;"
                  .context=${{ kind: 'policy_baseline', resourceId: baseline.id }}
                ></capability-extension>`
              : ''
          }

          <div class="yaml-editor-intro">
            <h3 class="yaml-editor-title">Active policy</h3>
            <p class="model-io-hint">
              This is the policy running right now. Edit it, validate it, then
              save. Saving shows a diff before anything is applied.
            </p>
          </div>
          <div class="yaml-editor-actions">
            ${
              this._features['policy_simulation'] === true
                ? html`<sl-button
                    size="small"
                    @click=${() => {
                      this._showSimulation = !this._showSimulation;
                    }}
                    >Simulate</sl-button
                  >`
                : ''
            }
            <sl-button
              size="small"
              ?disabled=${!this._yamlDirty}
              @click=${this._revertYamlDraft}
            >
              Revert
            </sl-button>
            <sl-button
              size="small"
              data-testid="policy-yaml-validate"
              ?loading=${this._yamlValidating}
              ?disabled=${this._yamlUnavailable}
              @click=${this._handleValidateClick}
            >
              Validate
            </sl-button>
            <sl-button
              size="small"
              variant="primary"
              data-testid="policy-yaml-save"
              ?loading=${this._isUploading}
              ?disabled=${this._yamlUnavailable}
              @click=${this._saveYamlDraft}
            >
              Save
            </sl-button>
          </div>
        </div>

        <!-- Next to Save, not under the 22-row editor where it landed off
             screen (governance-3). -->
        ${
          this._yamlErrors.length > 0
            ? html`
                <sl-alert
                  variant="danger"
                  open
                  class="yaml-feedback"
                  data-testid="policy-yaml-errors"
                  tabindex="-1"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <strong>This YAML was not applied.</strong>
                  <ul class="yaml-error-list">
                    ${this._yamlErrors.map(
                      (item) => html`
                        <li>
                          ${
                            item.path ? html`<code>${item.path}</code>: ` : ''
                          }${item.message}
                        </li>
                      `
                    )}
                  </ul>
                </sl-alert>
              `
            : ''
        }
        ${this._showSimulation ? html`<policy-simulator .draftYaml=${this._yamlDraft}></policy-simulator>` : ''}
        ${
          // An empty editor would read as an empty policy. When the export
          // failed and nothing has been typed, say so and offer a retry.
          this._yamlUnavailable
            ? html`<div
                class="yaml-load-error"
                role="alert"
                data-testid="policy-yaml-load-error"
              >
                <span>Could not load the current policy as YAML.</span>
                <sl-button
                  size="small"
                  data-testid="policy-yaml-load-retry"
                  ?loading=${this._currentExportRetrying}
                  @click=${this._retryCurrentExport}
                  >Retry</sl-button
                >
              </div>`
            : html`<sl-textarea
                class="yaml-editor"
                data-testid="policy-yaml-editor"
                label="Policy YAML"
                rows="22"
                resize="vertical"
                spellcheck="false"
                .value=${this._yamlDraft}
                @sl-input=${(e: any) => this._onYamlDraftInput(e.target.value)}
              ></sl-textarea>`
        }
        ${
          this._yamlWarnings.length > 0
            ? html`
                <sl-alert variant="warning" open class="yaml-feedback">
                  <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                  <ul class="yaml-error-list">
                    ${this._yamlWarnings.map((item) => html`<li>${item}</li>`)}
                  </ul>
                </sl-alert>
              `
            : ''
        }
        ${
          this._yamlNotice
            ? html`
                <sl-alert variant="success" open class="yaml-feedback">
                  <sl-icon slot="icon" name="check-circle"></sl-icon>
                  ${this._yamlNotice}
                </sl-alert>
              `
            : ''
        }

        <sl-details summary="Policy file format and example">
          <p class="model-io-hint">
            Preloop supports declarative policy-as-code. One file defines MCP
            servers, approval workflows, tool rules, and model I/O rules.
          </p>
          <pre
            style="background: var(--sl-color-neutral-100); padding: var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); font-size: var(--sl-font-size-small); overflow-x: auto;"
          ><code>version: "1.0"
metadata:
  name: "Production Safeguards"
  description: "Safety policies for production environment"

approval_workflows:
  - name: "Critical Operations"
    approval_type: standard
    approvals_required: 2
    timeout_seconds: 600
    is_default: true

tools:
  - name: "shell"
    action: require_approval
    policy: "Critical Operations"
    condition: 'args.command.contains("rm") || args.command.contains("sudo")'

  - name: "file_write"
    action: require_approval
    policy: "Critical Operations"

model_io:
  - id: deny-pii-in-prompts
    target: model.request
    detectors:
      pii:
        types: [email, phone, credit_card]
    conditions:
      - expression: "pii.found == true"
        action: deny

defaults:
  require_approval: false
  enabled: true</code></pre>
        </sl-details>
        <!-- Version Management Section -->
        ${this.renderVersionsSection()}
      </div>
    `;
  }

  private renderVersionsSection() {
    // Defence in depth: the API layer already normalises the payload, and a
    // list this template can iterate is worth more than a correct type.
    const versions = Array.isArray(this._versions) ? this._versions : [];
    return html`
      <div class="versions-section">
        <div class="versions-header">
          <h3>Version history</h3>
          <div class="versions-actions">
            <sl-button
              size="small"
              variant="primary"
              @click=${() => (this._showSaveVersionDialog = true)}
            >
              <sl-icon slot="prefix" name="save"></sl-icon>
              Save version
            </sl-button>
            <sl-button
              size="small"
              @click=${() => (this._showPruneDialog = true)}
              ?disabled=${versions.length === 0}
            >
              <sl-icon slot="prefix" name="trash"></sl-icon>
              Prune old versions
            </sl-button>
            <sl-button
              size="small"
              @click=${() => this.loadVersions()}
              ?loading=${this._loadingVersions}
            >
              <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
              Refresh
            </sl-button>
          </div>
        </div>

        ${
          this._loadingVersions
            ? html`
                <div class="loading-container">
                  <sl-spinner></sl-spinner>
                </div>
              `
            : versions.length === 0
              ? html`
                  <div class="empty-versions">
                    <sl-icon
                      name="clock-history"
                      style="font-size: 3rem; margin-bottom: var(--sl-spacing-medium);"
                    ></sl-icon>
                    <p>No versions saved yet.</p>
                    <p style="font-size: var(--sl-font-size-small);">
                      Save a version to create a snapshot of your current policy
                      configuration.
                    </p>
                  </div>
                `
              : html`
                  <div class="version-list">
                    ${repeat(
                      versions,
                      (v) => v.id,
                      (version) => this.renderVersionItem(version)
                    )}
                  </div>
                `
        }
      </div>
    `;
  }

  private renderVersionItem(version: PolicyVersion) {
    const isExpanded = this._expandedVersions.has(version.id);

    return html`
      <div class="version-item ${version.is_active ? 'active' : ''}">
        <div
          class="version-header"
          @click=${() => this.toggleVersionExpanded(version.id)}
        >
          <div class="version-info">
            <sl-icon
              name=${isExpanded ? 'chevron-down' : 'chevron-right'}
            ></sl-icon>
            <span class="version-number">v${version.version_number}</span>
            <div class="version-meta">
              <span class="version-description">
                ${version.description || 'No description'}
              </span>
              <span class="version-date">
                ${this.formatVersionDate(version.created_at)}
                ${
                  version.created_by_user_id
                    ? ` by ${version.created_by_user_id}`
                    : ''
                }
              </span>
            </div>
          </div>
          <div class="version-badges">
            ${
              version.is_active
                ? html`<sl-badge variant="success">Active</sl-badge>`
                : ''
            }
            ${
              version.tag
                ? html`<sl-badge variant="primary">${version.tag}</sl-badge>`
                : ''
            }
          </div>
          <div
            class="version-actions"
            @click=${(e: Event) => e.stopPropagation()}
          >
            <sl-tooltip content="View diff">
              <sl-icon-button
                name="file-diff"
                label=${`View diff for v${version.version_number}`}
                @click=${() => this.openRollbackPreview(version, false)}
                ?disabled=${version.is_active}
              ></sl-icon-button>
            </sl-tooltip>
            <sl-tooltip content="Roll back to this version">
              <sl-icon-button
                name="arrow-counterclockwise"
                label=${`Roll back to v${version.version_number}`}
                @click=${() => this.openRollbackPreview(version, true)}
                ?disabled=${version.is_active}
              ></sl-icon-button>
            </sl-tooltip>
            <sl-tooltip content="Edit tag">
              <sl-icon-button
                name="tag"
                label=${`Edit tag for v${version.version_number}`}
                @click=${() => this.openTagDialog(version)}
              ></sl-icon-button>
            </sl-tooltip>
            <sl-tooltip content="Delete">
              <sl-icon-button
                name="trash"
                label=${`Delete v${version.version_number}`}
                @click=${() => this.deleteVersion(version)}
                ?disabled=${version.is_active || this._deletingVersion}
              ></sl-icon-button>
            </sl-tooltip>
          </div>
        </div>
        ${
          isExpanded
            ? html`
                <div class="version-details">
                  <div class="version-stats">
                    <div class="version-stat">
                      <sl-icon name="hdd-network"></sl-icon>
                      <span>
                        ${version.snapshot_summary?.mcp_servers_count ?? 0} MCP
                        servers
                      </span>
                    </div>
                    <div class="version-stat">
                      <sl-icon name="tools"></sl-icon>
                      <span>
                        ${version.snapshot_summary?.tools_count ?? 0} tools
                      </span>
                    </div>
                    <div class="version-stat">
                      <sl-icon name="shield-check"></sl-icon>
                      <span>
                        ${version.snapshot_summary?.policies_count ?? 0}
                        policies
                      </span>
                    </div>
                  </div>
                </div>
              `
            : ''
        }
      </div>
    `;
  }

  private renderSaveVersionDialog() {
    return html`
      <sl-dialog
        label="Save version"
        ?open=${this._showSaveVersionDialog}
        @sl-request-close=${() => (this._showSaveVersionDialog = false)}
      >
        <p style="margin-top: 0;">
          Create a snapshot of your current policy configuration. You can
          rollback to this version later if needed.
        </p>

        <div class="form-field">
          <label class="form-label">Description</label>
          <sl-textarea
            aria-label="Version description"
            placeholder="Optional description of this version"
            .value=${this._versionForm.description}
            @sl-input=${(e: any) =>
              (this._versionForm = {
                ...this._versionForm,
                description: e.target.value,
              })}
            rows="3"
          ></sl-textarea>
        </div>

        <div class="form-field">
          <label class="form-label">Tag (optional)</label>
          <sl-input
            aria-label="Version tag"
            placeholder="e.g., production-v1, stable, release-2024-01"
            .value=${this._versionForm.tag}
            @sl-input=${(e: any) =>
              (this._versionForm = {
                ...this._versionForm,
                tag: e.target.value,
              })}
          ></sl-input>
          <small style="color: var(--console-meta-color);">
            Tagged versions can be protected from pruning.
          </small>
        </div>

        <div slot="footer" class="dialog-footer">
          <sl-button @click=${() => (this._showSaveVersionDialog = false)}>
            Cancel
          </sl-button>
          <sl-button
            variant="primary"
            @click=${() => this.createVersion()}
            ?loading=${this._savingVersion}
          >
            Save version
          </sl-button>
        </div>
      </sl-dialog>
    `;
  }

  private renderPruneVersionsDialog() {
    return html`
      <sl-dialog
        label="Prune old versions"
        ?open=${this._showPruneDialog}
        @sl-request-close=${() => (this._showPruneDialog = false)}
      >
        <p style="margin-top: 0;">
          Remove old versions to save space. Configure the criteria for which
          versions to keep.
        </p>

        <div class="form-field">
          <label class="form-label">Keep versions newer than (days)</label>
          <sl-input
            aria-label="Days of versions to keep"
            type="number"
            min="1"
            .value=${String(this._pruneForm.keepDays)}
            @sl-input=${(e: any) =>
              (this._pruneForm = {
                ...this._pruneForm,
                keepDays: parseInt(e.target.value) || 30,
              })}
          ></sl-input>
        </div>

        <div class="form-field">
          <label class="form-label">Minimum versions to keep</label>
          <sl-input
            aria-label="Minimum versions to keep"
            type="number"
            min="1"
            .value=${String(this._pruneForm.minVersionsToKeep)}
            @sl-input=${(e: any) =>
              (this._pruneForm = {
                ...this._pruneForm,
                minVersionsToKeep: parseInt(e.target.value) || 5,
              })}
          ></sl-input>
        </div>

        <div class="form-field">
          <div
            style="display: flex; justify-content: space-between; align-items: center;"
          >
            <label class="form-label" style="margin-bottom: 0;">
              Keep tagged versions
            </label>
            <sl-switch
              ?checked=${this._pruneForm.keepTagged}
              @sl-change=${(e: any) =>
                (this._pruneForm = {
                  ...this._pruneForm,
                  keepTagged: e.target.checked,
                })}
            ></sl-switch>
          </div>
          <small style="color: var(--console-meta-color);">
            Tagged versions will not be deleted regardless of age.
          </small>
        </div>

        <div slot="footer" class="dialog-footer">
          <sl-button @click=${() => (this._showPruneDialog = false)}>
            Cancel
          </sl-button>
          <sl-button
            variant="danger"
            outline
            @click=${() => this.pruneVersions()}
            ?loading=${this._pruningVersions}
          >
            Prune versions
          </sl-button>
        </div>
      </sl-dialog>
    `;
  }

  private renderTagVersionDialog() {
    return html`
      <sl-dialog
        label="Edit version tag"
        ?open=${this._showTagDialog}
        @sl-request-close=${() => {
          this._showTagDialog = false;
          this._versionToTag = null;
        }}
      >
        ${
          this._versionToTag
            ? html`
                <p style="margin-top: 0;">
                  Update the tag for version
                  ${this._versionToTag.version_number}. Leave empty to remove
                  the tag.
                </p>

                <div class="form-field">
                  <label class="form-label">Tag</label>
                  <sl-input
                    aria-label="Version tag"
                    placeholder="e.g., production-v1, stable"
                    .value=${this._tagForm.tag}
                    @sl-input=${(e: any) =>
                      (this._tagForm = { tag: e.target.value })}
                  ></sl-input>
                </div>

                <div slot="footer" class="dialog-footer">
                  <sl-button
                    @click=${() => {
                      this._showTagDialog = false;
                      this._versionToTag = null;
                    }}
                  >
                    Cancel
                  </sl-button>
                  <sl-button
                    variant="primary"
                    @click=${() =>
                      this.tagVersion(
                        this._versionToTag!.id,
                        this._tagForm.tag
                      )}
                    ?loading=${this._taggingVersion}
                  >
                    Save tag
                  </sl-button>
                </div>
              `
            : ''
        }
      </sl-dialog>
    `;
  }

  private renderRollbackConfirmDialog() {
    const preview = this._rollbackPreview?.changes ?? null;
    const added = preview?.changes?.added ?? [];
    const modified = preview?.changes?.modified ?? [];
    const removed = preview?.changes?.removed ?? [];
    return html`
      <sl-dialog
        label=${
          this._rollbackConfirmVisible ? 'Roll back to version' : 'Version diff'
        }
        ?open=${this._showRollbackDialog}
        @sl-request-close=${() => {
          this._showRollbackDialog = false;
          this._rollbackPreview = null;
          this._versionToRollback = null;
        }}
        style="--width: 700px;"
      >
        ${
          this._versionToRollback
            ? html`
                ${
                  this._rollbackConfirmVisible
                    ? html`
                        <div class="rollback-warning">
                          <sl-icon name="exclamation-triangle"></sl-icon>
                          <div>
                            <strong>Warning:</strong> Rolling back will replace
                            your current policy configuration with the snapshot
                            from version
                            ${this._versionToRollback.version_number}. This
                            action cannot be automatically undone.
                          </div>
                        </div>
                      `
                    : html`
                        <p style="margin-top: 0;">
                          Diff for version
                          ${this._versionToRollback.version_number}.
                        </p>
                      `
                }
                ${
                  this._rollbackPreview
                    ? html`
                        <p style="margin-top: 0;">
                          ${
                            preview?.has_changes
                              ? 'The following changes will be made:'
                              : 'No changes would be made by this rollback.'
                          }
                        </p>

                        ${
                          preview?.has_changes
                            ? html`
                                <div class="diff-container">
                                  ${
                                    added.length > 0
                                      ? html`
                                          <div class="diff-section">
                                            <div class="diff-section-title">
                                              <sl-icon
                                                name="plus-circle-fill"
                                                style="color: var(--sl-color-success-600);"
                                              ></sl-icon>
                                              Added (${added.length})
                                            </div>
                                            ${added.map(
                                              (change) => html`
                                                <div class="diff-item added">
                                                  <strong
                                                    >${change.category}:</strong
                                                  >
                                                  ${change.name}
                                                  ${
                                                    change.details
                                                      ? html`<br /><small
                                                            >${change.details}</small
                                                          >`
                                                      : ''
                                                  }
                                                </div>
                                              `
                                            )}
                                          </div>
                                        `
                                      : ''
                                  }
                                  ${
                                    modified.length > 0
                                      ? html`
                                          <div class="diff-section">
                                            <div class="diff-section-title">
                                              <sl-icon
                                                name="pencil-fill"
                                                style="color: var(--sl-color-warning-600);"
                                              ></sl-icon>
                                              Modified (${modified.length})
                                            </div>
                                            ${modified.map(
                                              (change) => html`
                                                <div class="diff-item modified">
                                                  <strong
                                                    >${change.category}:</strong
                                                  >
                                                  ${change.name}
                                                  ${
                                                    change.details
                                                      ? html`<br /><small
                                                            >${change.details}</small
                                                          >`
                                                      : ''
                                                  }
                                                </div>
                                              `
                                            )}
                                          </div>
                                        `
                                      : ''
                                  }
                                  ${
                                    removed.length > 0
                                      ? html`
                                          <div class="diff-section">
                                            <div class="diff-section-title">
                                              <sl-icon
                                                name="dash-circle-fill"
                                                style="color: var(--sl-color-danger-600);"
                                              ></sl-icon>
                                              Removed (${removed.length})
                                            </div>
                                            ${removed.map(
                                              (change) => html`
                                                <div class="diff-item removed">
                                                  <strong
                                                    >${change.category}:</strong
                                                  >
                                                  ${change.name}
                                                  ${
                                                    change.details
                                                      ? html`<br /><small
                                                            >${change.details}</small
                                                          >`
                                                      : ''
                                                  }
                                                </div>
                                              `
                                            )}
                                          </div>
                                        `
                                      : ''
                                  }
                                </div>
                              `
                            : ''
                        }
                      `
                    : html`
                        <div class="loading-container">
                          <sl-spinner></sl-spinner>
                        </div>
                      `
                }

                <div slot="footer" class="dialog-footer">
                  <sl-button
                    @click=${() => {
                      this._showRollbackDialog = false;
                      this._rollbackPreview = null;
                      this._versionToRollback = null;
                    }}
                  >
                    Cancel
                  </sl-button>
                  ${
                    this._rollbackConfirmVisible
                      ? html`
                          <sl-button
                            variant="danger"
                            outline
                            @click=${() =>
                              this.rollbackToVersion(
                                this._versionToRollback!.id,
                                false
                              )}
                            ?loading=${this._rollingBack}
                            ?disabled=${!preview?.has_changes}
                          >
                            Roll back
                          </sl-button>
                        `
                      : ''
                  }
                </div>
              `
            : ''
        }
      </sl-dialog>
    `;
  }

  private renderDiffDialog() {
    // Read the three buckets once, tolerating a payload that is missing any
    // of them: a throw here would abort the render of every later dialog.
    const added = this._diffResult?.changes?.added ?? [];
    const modified = this._diffResult?.changes?.modified ?? [];
    const removed = this._diffResult?.changes?.removed ?? [];
    return html`
      <sl-dialog
        label="Preview policy changes"
        ?open=${this._showDiffDialog}
        @sl-request-close=${this._cancelDiffPreview}
        style="--width: 700px;"
      >
        ${
          this._diffResult
            ? html`
                <p style="margin-top: 0;">
                  ${
                    this._diffResult.summary ||
                    (this._diffResult.has_changes
                      ? 'The following changes will be applied:'
                      : 'No changes detected.')
                  }
                </p>
                ${
                  this._diffResult.has_changes
                    ? html`
                        <div class="diff-container">
                          ${
                            added.length > 0
                              ? html`
                                  <div class="diff-section">
                                    <div class="diff-section-title">
                                      <sl-icon
                                        name="plus-circle-fill"
                                        style="color: var(--sl-color-success-600);"
                                      ></sl-icon>
                                      Added (${added.length})
                                    </div>
                                    ${added.map(
                                      (change) => html`
                                        <div class="diff-item added">
                                          <strong>${change.category}:</strong>
                                          ${change.name}
                                          ${
                                            change.details
                                              ? html`<br /><small
                                                    >${change.details}</small
                                                  >`
                                              : ''
                                          }
                                        </div>
                                      `
                                    )}
                                  </div>
                                `
                              : ''
                          }
                          ${
                            modified.length > 0
                              ? html`
                                  <div class="diff-section">
                                    <div class="diff-section-title">
                                      <sl-icon
                                        name="pencil-fill"
                                        style="color: var(--sl-color-warning-600);"
                                      ></sl-icon>
                                      Modified (${modified.length})
                                    </div>
                                    ${modified.map(
                                      (change) => html`
                                        <div class="diff-item modified">
                                          <strong>${change.category}:</strong>
                                          ${change.name}
                                          ${
                                            change.details
                                              ? html`<br /><small
                                                    >${change.details}</small
                                                  >`
                                              : ''
                                          }
                                        </div>
                                      `
                                    )}
                                  </div>
                                `
                              : ''
                          }
                          ${
                            removed.length > 0
                              ? html`
                                  <div class="diff-section">
                                    <div class="diff-section-title">
                                      <sl-icon
                                        name="dash-circle-fill"
                                        style="color: var(--sl-color-danger-600);"
                                      ></sl-icon>
                                      Removed (${removed.length})
                                    </div>
                                    ${removed.map(
                                      (change) => html`
                                        <div class="diff-item removed">
                                          <strong>${change.category}:</strong>
                                          ${change.name}
                                          ${
                                            change.details
                                              ? html`<br /><small
                                                    >${change.details}</small
                                                  >`
                                              : ''
                                          }
                                        </div>
                                      `
                                    )}
                                  </div>
                                `
                              : ''
                          }
                        </div>
                      `
                    : ''
                }
              `
            : html`
                <div class="loading-container">
                  <sl-spinner></sl-spinner>
                </div>
              `
        }

        <div slot="footer" class="dialog-footer">
          <sl-button @click=${this._cancelDiffPreview}> Cancel </sl-button>
          <sl-button
            variant="primary"
            @click=${this.applyPolicyFile}
            ?loading=${this._isUploading}
            ?disabled=${!this._diffResult?.has_changes}
          >
            Apply changes
          </sl-button>
        </div>
      </sl-dialog>
    `;
  }

  /** Keep the YAML editor honest: reload the export when the tab opens. */
  private _handleTabShow = (event: CustomEvent) => {
    const name = (event.detail as { name?: string })?.name;
    if (!name) {
      return;
    }
    if (this._activeTab === 'sensitive-data')
      this._sensitivePanelVisited = true;
    this._activeTab = name;
    if (name === 'tools-seen') void this._loadRegistry();
    if (name === 'files' && !this._yamlDirty) {
      void this._refreshCurrentExport();
    }
    if (name === 'sensitive-data') {
      void this._loadSensitiveOptions();
    }
  };

  /** Agent and server pickers for the Sensitive data tab, loaded on first open. */
  private async _loadSensitiveOptions() {
    if (this._sensitiveOptionsLoaded) return;
    this._sensitiveOptionsLoaded = true;
    const [agents, servers] = await Promise.allSettled([
      // The endpoint caps a page at 100.
      getAccountAgents({ limit: 100 }),
      getMCPServers(),
    ]);
    const failed = [
      agents.status === 'rejected' ? 'agents' : '',
      servers.status === 'rejected' ? 'MCP servers' : '',
    ].filter(Boolean);
    this._sensitiveOptionsError = failed.length
      ? `Could not load the ${failed.join(' and ')} list, so those pickers are empty. Reload to try again.`
      : '';
    if (failed.length) this._sensitiveOptionsLoaded = false;
    if (agents.status === 'fulfilled') {
      this._sensitiveAgents = agents.value.items.map((agent) => ({
        id: agent.id,
        name: agent.display_name || agent.id,
      }));
    }
    if (servers.status === 'fulfilled') {
      this._sensitiveServers = servers.value
        .map((server: any) => String(server.name || ''))
        .filter(Boolean);
    }
  }

  /** Sensitive data tab Save: same diff dialog and import path as YAML. */
  private _handleSensitiveSave = async (
    event: CustomEvent<{ yaml: string }>
  ) => {
    this._error = null;
    this._pendingYamlSave = false;
    this._pendingSensitiveSave = true;
    await this.previewPolicyFile(
      new File([event.detail.yaml], 'policies.yaml', {
        type: 'application/x-yaml',
      })
    );
  };

  render() {
    if (this._permissionDenied) {
      return html`<permission-denied
        required-permission="view_policies"
      ></permission-denied>`;
    }
    return html`
      <view-header
        headerText="Policies"
        description=${
          this._activeTab === 'governance' &&
          hasCapability(this._features, 'governance_review')
            ? 'The AI usage policy the weekly review checks sessions against. It reports and never blocks work.'
            : 'Instance rules for tool calls and model input and output. Unlisted MCP tools follow the policy defaults.'
        }
        width="extra-wide"
      >
        ${
          this._activeTab === 'governance' &&
          hasCapability(this._features, 'governance_review')
            ? nothing
            : html`<div slot="main-column" class="rule-actions">
                <sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${this._loading || !this._canManagePolicies}
                  @click=${this._openGenerateDialog}
                >
                  <sl-icon slot="prefix" name="magic"></sl-icon>
                  Describe a change
                </sl-button>
                <sl-button
                  size="small"
                  ?disabled=${this._loading || (!this._canManageTools && !this._canManagePolicies)}
                  @click=${() => this.openModelIODialog()}
                >
                  <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                  Add rule
                </sl-button>
                <sl-tooltip
                  content="Apply a policy YAML file, with a diff first"
                >
                  <sl-button
                    size="small"
                    ?loading=${this._isUploading}
                    @click=${this._triggerImport}
                  >
                    <sl-icon slot="prefix" name="upload"></sl-icon>
                    Import YAML
                  </sl-button>
                </sl-tooltip>
                <sl-tooltip content="Download the active policy as YAML">
                  <sl-button
                    size="small"
                    ?loading=${this._isExporting}
                    @click=${this.exportPolicies}
                  >
                    <sl-icon slot="prefix" name="download"></sl-icon>
                    Export YAML
                  </sl-button>
                </sl-tooltip>
              </div>`
        }
      </view-header>

      <input
        aria-label="Import policy file"
        type="file"
        id="policy-file-input"
        accept=".yaml,.yml,.json"
        @change=${this.handleFileUpload}
        style="display: none"
      />

      <div class="column-layout extra-wide">
        <div class="main-column">
          ${
            this._error
              ? html`
                  <sl-alert variant="danger" open closable>
                    <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                    <strong>Error:</strong> ${this._error}
                  </sl-alert>
                `
              : ''
          }
          ${
            this._loading
              ? html`
                  <div class="loading-container">
                    <sl-spinner style="font-size: 2rem;"></sl-spinner>
                  </div>
                `
              : html`
                  <sl-tab-group @sl-tab-show=${this._handleTabShow}>
                    <sl-tab
                      slot="nav"
                      panel="rules"
                      ?active=${this._activeTab === 'rules'}
                    >
                      Rules
                    </sl-tab>
                    <sl-tab
                      slot="nav"
                      panel="files"
                      ?active=${this._activeTab === 'files'}
                    >
                      YAML
                    </sl-tab>
                    <sl-tab
                      slot="nav"
                      panel="sensitive-data"
                      ?active=${this._activeTab === 'sensitive-data'}
                    >
                      Sensitive data
                    </sl-tab>
                    ${
                      // Tag based access rules come from an extension plugin;
                      // the tab exists only where /features reports them.
                      hasCapability(this._features, 'abac_rules')
                        ? html`<sl-tab
                            slot="nav"
                            panel="access-rules"
                            ?active=${this._activeTab === 'access-rules'}
                          >
                            Access rules
                          </sl-tab>`
                        : ''
                    }
                    ${
                      // The governance review is an extension plugin too.
                      hasCapability(this._features, 'governance_review')
                        ? html`<sl-tab
                            slot="nav"
                            panel="governance"
                            ?active=${this._activeTab === 'governance'}
                          >
                            AI usage policy
                          </sl-tab>`
                        : ''
                    }

                    <sl-tab
                      slot="nav"
                      panel="tools-seen"
                      ?active=${this._activeTab === 'tools-seen'}
                      >Tools seen</sl-tab
                    >
                    <sl-tab-panel name="tools-seen"
                      >${this._activeTab === 'tools-seen' ? this._renderRegistry() : nothing}</sl-tab-panel
                    >
                    <sl-tab-panel name="rules">
                      ${this._activeTab === 'rules' ? this.renderRulesTab() : nothing}
                    </sl-tab-panel>
                    <sl-tab-panel name="files">
                      ${this._activeTab === 'files' ? this.renderPolicyFilesTab() : nothing}
                    </sl-tab-panel>
                    <sl-tab-panel name="sensitive-data">
                      ${
                        this._activeTab === 'sensitive-data' ||
                        this._sensitivePanelVisited
                          ? html`<sensitive-data-panel
                              .policyYaml=${this._currentExportYaml}
                              .agents=${this._sensitiveAgents}
                              .tools=${[
                                ...new Set(
                                  this._tools.map((tool) => tool.name)
                                ),
                              ]}
                              .servers=${this._sensitiveServers}
                              .optionsError=${this._sensitiveOptionsError}
                              .saving=${this._isUploading}
                              @sensitive-data-save=${this._handleSensitiveSave}
                            ></sensitive-data-panel>`
                          : nothing
                      }
                    </sl-tab-panel>
                    ${
                      hasCapability(this._features, 'abac_rules')
                        ? html`<sl-tab-panel name="access-rules">
                            ${
                              this._activeTab === 'access-rules'
                                ? html`<capability-extension
                                    name="access-rules"
                                    .context=${{
                                      resourceType: new URLSearchParams(
                                        window.location.search
                                      ).get('resource_type'),
                                      resourceId: new URLSearchParams(
                                        window.location.search
                                      ).get('resource_id'),
                                    }}
                                  ></capability-extension>`
                                : ''
                            }
                          </sl-tab-panel>`
                        : ''
                    }
                    ${
                      hasCapability(this._features, 'governance_review')
                        ? html`<sl-tab-panel name="governance">
                            ${
                              this._activeTab === 'governance'
                                ? html`<governance-policy-panel
                                    .canManage=${this._canManagePolicies}
                                    .canManageAccount=${this._canManageAccount}
                                  ></governance-policy-panel>`
                                : ''
                            }
                          </sl-tab-panel>`
                        : ''
                    }
                  </sl-tab-group>
                  ${this._showModelIODialog ? this.renderModelIODialog() : nothing}
                  ${
                    // Page level, not inside the YAML tab: the Sensitive data
                    // tab saves through the same diff dialog and a dialog in
                    // a hidden tab panel never shows.
                    this.renderDiffDialog()
                  }
                  ${this.renderSaveVersionDialog()}
                  ${this.renderPruneVersionsDialog()}
                  ${this.renderTagVersionDialog()}
                  ${this.renderRollbackConfirmDialog()}
                  <policy-generate-dialog
                    .open=${this._showGenerateDialog}
                    .currentYaml=${this._currentExportYaml}
                    .workflows=${this._approvalPolicies}
                    @policy-saved=${this._onGeneratedSaved}
                    @closed=${() => (this._showGenerateDialog = false)}
                  ></policy-generate-dialog>
                `
          }
        </div>
        <div class="side-column"></div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'policies-view': PoliciesView;
  }
}
