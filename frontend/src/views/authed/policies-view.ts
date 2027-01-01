import { pageCrumb } from '../../components/page-crumb';
import { disclose } from '../../console-motion';
import { approvalRouteLabel } from '../../utils/approval-route-label';
import { toolLabel } from '../../utils/tool-label';
import { focusConsoleHeading } from '../../console-transition';
import { pageTitle } from '../../utils/page-title';
import { rulesTabs, toolsLayout } from '../../components/tools-route';
import {
  canonicalRulesAddress,
  focusRulesPage,
  rulesMore,
} from '../../components/rule-navigation';
import '../../components/rule-directory';
import type { ConsoleShell } from './console-shell';
import '../../components/discovery-rule-form';
import type { RulePanels } from './rule-panels';
import './rule-panels';
import { mounted } from '../../components/agent-fill';
import type { FormRequest } from '../../services/console-form';
import {
  hasFileDraft,
  discardFileDraft,
  confirmDiscardYaml,
  staysInRules,
} from './rule-file-draft';
import {
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
  matchesConsoleReader,
  type ConsoleSession,
} from '../../console-session';
import { consoleHref, consolePanel } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
export {
  MODEL_IO_PRESETS,
  conditionTypeFor,
} from '../../utils/model-rule-options';
import { getConsoleAuthIdentity } from '../../utils/console-auth-identity';
import { openRuleEditor } from '../../utils/rule-motion';
import { canReviewToolRule } from '../../utils/rule-authority';
import { Router } from '../../router';
import {
  serverCoverage,
  type ServerCoverage,
  type ToolCoverage,
} from '../../utils/policy-tool-coverage';
import { parseDocument } from 'yaml';
import { REST_API_PREFIX } from '../../api-path';
import { ConsoleStatus } from '../../controllers/console-status';
import '../../components/approval-readiness';
import { formatCallDuration } from '../../utils/duration';
import { parseUTCDate } from '../../utils/date';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import { guard } from 'lit/directives/guard.js';
import {
  getToolRules,
  type ToolRuleIndexRow,
  getAccountAgents,
  getMCPServers,
  getApprovalWorkflows,
  getFeatures,
  fetchWithAuth,
  listModelIORules,
  patchModelIORule,
  deleteModelIORule,
  updateAccessRule,
  deleteAccessRule,
  getUserProfile,
  currentUserProfile,
  listPolicyVersions,
  normalizePolicyDiff,
  normalizePolicyRollback,
} from '../../api';
import '../../components/capability-extension';
import { hasCapability, capabilitiesOf } from '../../capabilities';
import type {
  AccessRule,
  ModelIORule,
  PolicyDiffResult,
  PolicyRollbackResult,
  PolicyVersion,
} from '../../api';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import type { RouterCommands, RouterLocation } from '../../router';
import { hasPermission, type UserPermissions } from '../../permissions';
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
import '../../components/policy-proposals';
import { proposalPrefix } from '../../components/rule-proposal-summary';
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
  @state() private _workflowLookupFailed = false;
  @state() private _loading = false;
  @state() private _error: string | null = null;
  @state() private _permissionDenied = false;
  /** Read-only governance editor for members without `manage_policies`. */
  @state() private _canManagePolicies = false;
  private _canReadTools = true;
  private _canReadWorkflows = true;
  private _canReadPolicies = false;

  private get proposing(): boolean {
    return (
      this._features?.rbac === true &&
      this._canReadPolicies &&
      !this._canManagePolicies
    );
  }
  private get proposeTools(): boolean {
    return (
      this._features?.rbac === true &&
      this._canReadPolicies &&
      this._canReadTools &&
      !this._canManageTools
    );
  }
  private get canDescribe(): boolean {
    return this._canManagePolicies || this.proposeTools;
  }
  private get describeHelp(): string {
    if (this.canDescribe) return '';
    return this.proposing
      ? 'To describe a tool proposal, ask for View tools (view_tools).'
      : 'Describe a change requires Change rules (manage_policies).';
  }
  @state() private _canManageWorkflows = false;
  @state() private _canManageTools = false;
  @state() private _canManageAccount = false;
  @state() private _features: { [key: string]: boolean | string[] } = {};

  // Access policies state
  @state() private _toolAccessRules: ToolAccessRule[] = [];

  // Model I/O content policies
  @state() private _modelIORules: ModelIORule[] = [];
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
      .coverage-header {
        --target: 32px;
        margin-block-end: var(--sl-spacing-medium);
        @media (max-width: 767px), (pointer: coarse) {
          --target: 44px;
        }
        ${toolsLayout}
      }
      @media (max-width: 767px), (pointer: coarse) {
        .coverage-header ~ .column-layout {
          --sl-input-height-small: 44px;
          --sl-input-font-size-small: var(--console-text-body);
        }
        .coverage-header ~ .column-layout :is(.server-row, summary),
        .coverage-header ~ .column-layout sl-menu-item::part(base) {
          min-height: 44px;
        }
        .coverage-header ~ .column-layout .rule-filters sl-button {
          flex: auto;
          min-width: 44px;
        }
      }
      sl-tab-group[page-tabs]::part(nav) {
        display: none;
      }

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

      .model-io-hint code {
        font-size: 0.8125rem;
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
  async onBeforeLeave(next: RouterLocation, commands: RouterCommands) {
    const cache = this.rulesSession?.cache ?? currentConsoleSession()?.cache;
    if (!this._yamlDirty && !hasFileDraft(cache)) return;
    if (this._yamlDirty) {
      if (
        isNewConsole() &&
        next.route?.reuseAcrossAliases &&
        next.route.component === this.localName
      )
        return;
    } else if (staysInRules(next)) return;
    if (!(await this._confirmDiscardYaml())) return commands.prevent();
    discardFileDraft(cache);
    this._yamlDirty = false;
  }

  private _confirmDiscardYaml(): Promise<boolean> {
    return confirmDiscardYaml();
  }

  private _beforeUnload = (event: BeforeUnloadEvent): void => {
    if (
      !this._yamlDirty &&
      !hasFileDraft(this.rulesSession?.cache ?? currentConsoleSession()?.cache)
    )
      return;
    event.preventDefault();
    event.returnValue = '';
  };

  private shell: ConsoleShell | null = null;

  disconnectedCallback() {
    this.shell?.removeEventListener('console-page-changed', this.renewReader);
    this.shell = null;
    this._dataRequest?.abort();
    window.removeEventListener('beforeunload', this._beforeUnload);
    window.removeEventListener('auth-change', this._onExportAuthChange);
    this._exportRequest?.abort();
    this._showGenerateDialog = false;
    super.disconnectedCallback();
  }

  @state() private rulesSession?: ConsoleSession;
  @state() private rulesAddress = '';
  @state() private resolvingRules = false;
  private routeRules(params: URLSearchParams): boolean {
    const session = currentConsoleSession();
    if (!session?.enabled || !isNewConsole() || this._yamlDirty) return false;
    const panel = this._linkedPanel(params);
    const address = canonicalRulesAddress();
    if (panel === 'rules') {
      if (params.get('editor') === 'advanced') {
        document.title = pageTitle('Model rules and server coverage');
        // On a reused host, onAfterEnter switches out the panel below.
        // Wait for that render instead of the previous panel's update.
        this.requestUpdate();
        void this.updateComplete.then(() => {
          if (!this.rulesSession) focusRulesPage(this);
        });
        return false;
      }
      if (
        params.has('from_approval') ||
        params.has('fromCase') ||
        params.has('rule')
      ) {
        Router.go('/console/rules/edit?' + params.toString() + location.hash);
        return true;
      }
    }
    this._activeTab =
      panel === 'rules' && params.get('defaults') === '1' ? 'defaults' : panel;
    this._exportRequest?.abort();
    this._showGenerateDialog = false;
    this.rulesAddress = address;
    this.rulesSession = session;
    this._loading = false;
    return true;
  }
  /** Open a form of one of the Rules tabs for the person. */
  async openConsoleForm(request: FormRequest): Promise<void> {
    const panels = await mounted(() =>
      this.renderRoot.querySelector<RulePanels>('rule-panels')
    );
    if (panels && !request.signal.aborted)
      await panels.openConsoleForm(request);
  }

  connectedCallback() {
    super.connectedCallback();
    this.shell = this.closest<ConsoleShell>('console-shell');
    this.shell?.addEventListener('console-page-changed', this.renewReader);
    window.addEventListener('beforeunload', this._beforeUnload);
    window.addEventListener('auth-change', this._onExportAuthChange);
    this._activeTab = this._linkedPanel(
      new URLSearchParams(window.location.search)
    );
    const start = (): void => {
      if (!this.isConnected) return;
      this.resolvingRules = false;
      if (!this.routeRules(new URLSearchParams(location.search)))
        void this._loadIfPermitted();
    };
    if (consoleSessionResolving()) {
      this.resolvingRules = true;
      void consoleSessionReady().then(start);
    } else start();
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
          'The rules page could not finish drawing. Reload to try again, and tell us if it keeps happening.',
          'danger'
        );
      }
      return undefined;
    }
  }

  /** The shell has reconciled this reader, including Classic without preferences. */
  private shellPermissions(): UserPermissions {
    if (!this.shell) return undefined;
    if (!this.shell.canReadPolicies) return [];
    const session = currentConsoleSession();
    if (session) return session.permissions;
    const profile = currentUserProfile();
    return profile && matchesConsoleReader(profile)
      ? profile.permissions
      : undefined;
  }

  private applyPermissions(permissions: UserPermissions): void {
    this._canReadPolicies = hasPermission(permissions, 'view_policies');
    this._permissionDenied = !this._canReadPolicies;
    this._canReadTools = hasPermission(permissions, 'view_tools');
    this._canReadWorkflows = hasPermission(permissions, 'view_approvals');
    this._canManageWorkflows = hasPermission(
      permissions,
      'manage_approval_routes'
    );
    this._canManageTools = canReviewToolRule(permissions);
    this._canManagePolicies = hasPermission(permissions, 'manage_policies');
    this._canManageAccount = hasPermission(permissions, 'manage_account');
  }

  protected willUpdate(changed: PropertyValues): void {
    // Check the final grants and focus before Shoelace disables its native button.
    if (
      changed.get('_canManagePolicies') === true &&
      !this.canDescribe &&
      this._canReadPolicies &&
      !this._showGenerateDialog &&
      this.shadowRoot?.activeElement?.matches('view-header #generate-policy')
    ) {
      this.focusPolicyHeading();
    }
  }

  private focusPolicyHeading(): void {
    const heading =
      this.renderRoot.querySelector('h1') ??
      this.renderRoot
        .querySelector('view-header')
        ?.shadowRoot?.querySelector('h1');
    if (heading) focusConsoleHeading(heading);
  }

  /** A profile change can retire the reader without another route entry. */
  private renewReader = (): void => {
    if (this.resolvingRules || !this.shell) return;
    if (this.rulesSession) {
      const session = currentConsoleSession();
      if (
        this.rulesSession.cache.disposed &&
        session?.enabled &&
        this.shell.canReadPolicies
      ) {
        // Filters use replaceState, so the entry address can be stale.
        this.rulesAddress = location.href;
        this.rulesSession = session;
      }
      return;
    }

    const permissions = this.shellPermissions();
    if (permissions === undefined) return;
    const denied = this._permissionDenied;
    const tools = this._canReadTools;
    const workflows = this._canReadWorkflows;
    const manager = this._canManagePolicies;
    this.applyPermissions(permissions);
    if (tools && !this._canReadTools) {
      this._tools = [];
      this._toolAccessRules = [];
    }
    if (workflows && !this._canReadWorkflows) this._approvalPolicies = [];
    if (
      this._permissionDenied ||
      manager !== this._canManagePolicies ||
      !this.canDescribe
    ) {
      this._exportRequest?.abort();
      void this._closeGenerateDialog();
    }
    if (this._permissionDenied) {
      this._dataRequest?.abort();
      this._modelIORules = [];
      this._loading = false;
    } else if (
      denied ||
      tools !== this._canReadTools ||
      workflows !== this._canReadWorkflows ||
      (this._loading && manager !== this._canManagePolicies)
    ) {
      void this.loadData();
    }
  };

  /** A gated route stays connected even when the shell hides its outlet. */
  private async _loadIfPermitted(): Promise<void> {
    this._loading = true;
    try {
      const permissions = this.shellPermissions();
      if (permissions === undefined) {
        const profile = await getUserProfile();
        if (!this.isConnected || (this.shell && !matchesConsoleReader(profile)))
          return;
        this.applyPermissions(profile.permissions);
      } else this.applyPermissions(permissions);
      if (this._permissionDenied) {
        this._loading = false;
        return;
      }
    } catch {
      // Keep the list readable, but don't open editors without a permission check.
      this._canReadPolicies =
        this._canManageTools =
        this._canManagePolicies =
          false;
    }
    const params = new URLSearchParams(location.search);
    if (params.has('from_approval') && this._canManageTools) {
      Router.go(
        consoleHref(
          '/console/rule-editor?from_approval=' +
            encodeURIComponent(params.get('from_approval')!)
        )
      );
      return;
    }
    if (await this.loadData()) this._openRuleLink(params);
  }

  private _linkedPanel(params: URLSearchParams): string {
    const panel = consolePanel(window.location.pathname, params);
    return panel &&
      [
        'access-rules',
        'files',
        'governance',
        'sensitive-data',
        'tools-seen',
      ].includes(panel)
      ? panel
      : 'rules';
  }

  /** A query-only panel change reuses both the view and its tab group. */
  onAfterEnter(location: RouterLocation): void {
    if (
      this._permissionDenied ||
      this.resolvingRules ||
      this.routeRules(location.searchParams)
    )
      return;
    const panel = this._linkedPanel(location.searchParams);
    if (this.rulesSession) {
      this.rulesSession = undefined;
      this._activeTab = panel;
      void this._loadIfPermitted();
      return;
    }
    if (this._loading) {
      this._activeTab = panel;
      return;
    }
    const group = this.renderRoot.querySelector('sl-tab-group');
    const available = group?.querySelector(`sl-tab[panel="${panel}"]`);
    group?.show(available ? panel : 'rules');
    if (!this._error) this._openRuleLink(location.searchParams);
  }

  private _openRuleLink(params: URLSearchParams): void {
    if (params.get('defaults') === '1') {
      void this._showPolicyTab('rules', true);
      return;
    }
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
    if (toolRule || name) {
      this.openEditor(this, null, toolRule, name || undefined);
    }
  }

  private openEditor(
    origin: HTMLElement,
    model: ModelIORule | null,
    rule?: ToolAccessRule | null,
    name?: string
  ): void {
    const toolTarget = !!(rule || name);
    const proposing = toolTarget ? this.proposeTools : this.proposing;
    const workflowOnly = !!rule && !rule.accessRuleId && !!rule.workflowId;
    if (
      !proposing &&
      !(toolTarget ? this._canManageTools : this._canManagePolicies)
    ) {
      showToast(
        toolTarget
          ? 'You need permission to manage tools.'
          : 'You need permission to manage rules.',
        'warning'
      );
      return;
    }
    const tool = rule
      ? { name: rule.toolName, source: rule.source, source_id: rule.sourceId }
      : name
        ? { name, source: 'builtin', source_id: this._ruleServer || null }
        : undefined;
    const back = new URL(location.href);
    back.searchParams.delete('tool');
    back.searchParams.delete('rule');
    const session = this.coverageSession;
    const advanced =
      workflowOnly ||
      proposing ||
      (session && (model || !canReviewToolRule(session.permissions)));
    openRuleEditor(origin, tool, rule?.accessRuleId || undefined, {
      model: model?.id,
      editor: advanced ? (proposing ? 'proposal' : 'advanced') : undefined,
      caller: workflowOnly ? 'member' : undefined,
      back: back.pathname + back.search + back.hash,
    });
  }

  private _dataRequest?: AbortController;

  private async loadData(): Promise<boolean> {
    // A replacement reader must not join an in-flight GET from the old scope.
    this._dataRequest?.abort();
    const { signal } = (this._dataRequest = new AbortController());
    this._loading = true;
    this._error = null;
    this._workflowLookupFailed = false;

    const coverage = this.coverageSession;
    try {
      const [tools, policies, featuresResponse, modelIORules] =
        await Promise.all([
          this._canReadTools ? getToolRules(signal) : [],
          this._canReadWorkflows && this.canReadRouting
            ? getApprovalWorkflows(undefined, signal).catch((error) => {
                // Coverage can still show model rules. Classic defaults need
                // the complete workflow list before the form is usable.
                if (!coverage) throw error;
                return null;
              })
            : [],
          getFeatures(),
          listModelIORules(signal),
          this._refreshCurrentExport(),
        ]);

      if (signal.aborted) return false;
      this._tools = tools;
      this._workflowLookupFailed = policies === null;
      this._approvalPolicies = policies ?? [];
      this._features = featuresResponse.features || {};
      if (
        (this._activeTab === 'governance' &&
          !hasCapability(this._features, 'governance_review')) ||
        (this._activeTab === 'access-rules' &&
          !hasCapability(this._features, 'abac_rules'))
      ) {
        this._activeTab = 'rules';
      }
      if (this._activeTab === 'sensitive-data')
        void this._loadSensitiveOptions();
      if (this._activeTab === 'tools-seen') void this._loadRegistry();
      this._modelIORules = modelIORules;

      // One row per access rule. Tools with a config but no rules keep a
      // derived row so a disabled tool or a workflow-only config still shows.
      this._toolAccessRules = this._tools.flatMap((tool): ToolAccessRule[] => {
        const accessRules = [
          ...(tool.caller_rules || []),
          ...(tool.access_rules || []),
        ];
        const rows: ToolAccessRule[] = accessRules.map((rule) => ({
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
        if (
          tool.access_rules?.length ||
          (rows.length && !tool.approval_workflow_id) ||
          !tool.config_id ||
          (tool.source === 'mcp' &&
            tool.is_enabled &&
            !tool.approval_workflow_id)
        ) {
          return rows;
        }
        return [
          ...rows,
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
      return true;
    } catch (err: any) {
      if (signal.aborted) return false;
      this._reportError(err, 'Failed to load data');
      console.error('Error loading policies data:', err);
      return false;
    } finally {
      if (!signal.aborted) this._loading = false;
    }
  }

  private _exportRequest?: AbortController;
  private _exportIdentity: string | null = null;

  private _onExportAuthChange = (): void => {
    if (this._exportIdentity !== getConsoleAuthIdentity()) {
      this._exportRequest?.abort();
      this._showGenerateDialog = false;
    }
  };

  /** A superseded export must neither open the dialog nor replace its baseline. */
  private async _refreshCurrentExport(
    request = new AbortController()
  ): Promise<boolean | null> {
    this._exportRequest?.abort();
    this._exportRequest = request;
    const identity = getConsoleAuthIdentity();
    this._exportIdentity = identity;
    const cache = currentConsoleSession()?.cache;
    const current = () =>
      this.isConnected &&
      !request.signal.aborted &&
      !cache?.disposed &&
      identity === getConsoleAuthIdentity();
    let yaml = '';
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/policies/export?format=yaml',
        { signal: request.signal }
      );
      if (!current()) return null;
      if (response.ok) yaml = await response.text();
    } catch {
      // Report a failed read only if it still belongs to this view.
    }
    if (!current()) return null;
    this._currentExportYaml = yaml;
    this._currentExportFailed = !yaml.trim();
    this._savedDefaults = this._currentExportFailed
      ? null
      : this._policyDefaults(yaml);
    if (this._currentExportFailed) return false;
    if (!this._yamlDirty) this._yamlDraft = yaml;
    return true;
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
   * Readers draft a scoped proposal locally. Managers need the current
   * policy for the full generator's diff.
   */
  private _openGenerateDialog = async () => {
    if (this._showGenerateDialog || !this.canDescribe) return;
    if (!this._canManagePolicies) {
      this._exportIdentity = getConsoleAuthIdentity();
      this._showGenerateDialog = true;
      return;
    }
    const cache = currentConsoleSession()?.cache;
    this._error = null;
    const request = new AbortController();
    const loaded = await this._refreshCurrentExport(request);
    if (
      loaded === null ||
      cache?.disposed ||
      request.signal.aborted ||
      this._exportIdentity !== getConsoleAuthIdentity()
    )
      return;
    if (!loaded) {
      this._error =
        'Could not load the current policy file, so there is nothing to ' +
        'describe a change against. Try again in a moment.';
      return;
    }
    this._showGenerateDialog = true;
  };

  private _closeGenerateDialog = async (event?: Event): Promise<void> => {
    if (!this._showGenerateDialog) return;
    this._showGenerateDialog = false;
    const identity = this._exportIdentity;
    const dialog =
      event?.currentTarget ??
      this.renderRoot.querySelector('policy-generate-dialog');
    const cache = currentConsoleSession()?.cache;
    // The file editor may hold unrelated unsaved work.
    if (event?.type === 'policy-saved') await this.loadData();
    // Wait for the modal to release its focus trap.
    await new Promise(requestAnimationFrame);
    if (
      this.isConnected &&
      !this._showGenerateDialog &&
      !cache?.disposed &&
      identity === getConsoleAuthIdentity() &&
      (!this.shadowRoot?.activeElement ||
        this.shadowRoot.activeElement === dialog)
    ) {
      if (this.canDescribe) {
        this.renderRoot.querySelector<HTMLElement>('#generate-policy')?.focus();
      } else if (this._canReadPolicies) {
        this.focusPolicyHeading();
      }
    }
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
      message: `Delete the tool rule for "${rule.toolName}"${rule.accessRule?.caller ? ' for ' + rule.accessRule.caller.label : ''}?`,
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
        throw new Error(
          error.detail?.message || 'Failed to preview the policy file'
        );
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
        throw new Error(
          error.detail?.message || 'Failed to apply the policy file'
        );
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
        this._yamlNotice = 'Policy file saved and applied.';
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
        throw new Error(error.detail || 'Failed to export the policy file');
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
      this._reportError(err, 'Failed to export the policy file');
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
      if (field === 'default_approval_route')
        doc.deleteIn(['defaults', 'default_approval_workflow']);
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
        (w) =>
          w.name ===
          (defaults.default_approval_route ??
            defaults.default_approval_workflow)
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
              label="Default approval route"
              data-testid="defaults-workflow"
              .value=${encodeURIComponent(String((defaults.default_approval_route ?? defaults.default_approval_workflow) || ''))}
              ?disabled=${disabled}
              @sl-change=${(event: Event) => this._setDefaults('default_approval_route', decodeURIComponent((event.target as HTMLSelectElement).value))}
            >
              ${this._approvalPolicies.map((workflow) => html`<sl-option value=${encodeURIComponent(workflow.name)}>${approvalRouteLabel(workflow.name)}</sl-option>`)}
            </sl-select>`
          : nothing
      }
      <p class="model-io-hint">
        ${this._yamlDirty ? 'Unsaved policy file changes.' : 'Changes use the policy file draft.'}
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
    if (
      isNewConsole() &&
      this._linkedPanel(new URLSearchParams(location.search)) !== name
    ) {
      Router.go(
        name === 'files'
          ? '/console/rules/policy-file'
          : '/console/rules?defaults=1'
      );
      return;
    }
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
        { path: '', message: 'The policy file is empty. Nothing to save.' },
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
        'The snapshot is removed for good. The active policy file is unchanged.',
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
        target: `tool:${toolLabel({ name: rule.toolName, source: rule.source })}`,
        id: toolLabel({ name: rule.toolName, source: rule.source }),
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
    const workflowOnly = !isTool && !!rule.toolRule?.workflowId;
    if (
      workflowOnly ||
      (isModel ? this.proposing : isTool && this.proposeTools)
    ) {
      return html`<sl-button
        size="small"
        @click=${(event: Event) => {
          event.stopPropagation();
          this.openEditor(
            event.currentTarget as HTMLElement,
            rule.modelRule,
            rule.toolRule
          );
        }}
        ?disabled=${workflowOnly && !this._canManageTools && !this.proposeTools}
        title=${workflowOnly && !this._canManageTools && !this.proposeTools ? 'Requires Change rules, Manage tools and View requests.' : ''}
        >${workflowOnly ? (this.proposeTools ? 'Propose rule' : 'Add member rule') : 'Propose change'}</sl-button
      >`;
    }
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
              @click=${(event: Event) => this.openEditor(event.currentTarget as HTMLElement, rule.modelRule, rule.toolRule)}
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

  private get canReadRouting(): boolean {
    const session = currentConsoleSession();
    return (
      !session?.enabled ||
      !isNewConsole() ||
      hasPermission(session.permissions, 'view_approvals')
    );
  }

  private renderRulesTab(advanced = false) {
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
      ${
        advanced
          ? nothing
          : guard(
              [
                this._yamlDraft,
                this._yamlUnavailable,
                this._canManagePolicies,
                this._approvalPolicies,
              ],
              () => this._renderDefaults()
            )
      }
      <div class="rule-search-row">
        <sl-input
          data-testid="rule-search"
          size="small"
          clearable
          placeholder="Search rules, tools, servers or proposal ID"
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
                      @click=${(rule.modelRule ? this.proposing || this._canManagePolicies : this.proposeTools || this._canManageTools) ? (event: Event) => this.openEditor(event.currentTarget as HTMLElement, rule.modelRule, rule.toolRule) : nothing}
                    >
                      <div class="access-rule-header">
                        <div class="access-rule-info">
                          <div class="access-rule-name">${rule.id}</div>
                          <div class="access-rule-source">
                            ${rule.toolRule?.sourceName || rule.target}
                            ${rule.toolRule?.workflowId && !rule.toolRule.accessRuleId ? ' · Tool default (route only)' : nothing}
                            ${rule.toolRule?.accessRule?.caller ? ' · Only ' + rule.toolRule.accessRule.caller.label : nothing}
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
                      ${
                        rule.toolRule?.accessRule?.member_decides
                          ? html`<div>
                              Decided by
                              ${rule.toolRule.accessRule.caller?.label}
                            </div>`
                          : this.canReadRouting
                            ? this._renderRuleWorkflow(
                                rule.key,
                                rule.action,
                                rule.toolRule?.workflowId,
                                rule.modelRule?.approval_workflow
                              )
                            : nothing
                      }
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
      if (!this._canManageWorkflows)
        return html`${approvalRouteLabel(workflow.name)}`;
      return html`<a
        href=${this._workflowEditorHref(workflow)}
        @click=${(event: Event) => event.stopPropagation()}
        >${approvalRouteLabel(workflow.name)}</a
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
        ${approvalRouteLabel(workflow.name)}${
          workflow.timeout_seconds
            ? ` · ${formatCallDuration(workflow.timeout_seconds * 1000)} route window`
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
      ${this._canManageWorkflows ? html`<a href=${this._workflowEditorHref(workflow)}> Edit route </a>` : nothing}
    </details>`;
  }

  private _workflowEditorHref(workflow?: ApprovalWorkflow): string {
    return workflow
      ? consoleHref(
          `/console/inbox/approval-routes?edit_workflow=${encodeURIComponent(workflow.id)}`
        )
      : '/console/inbox/approval-routes';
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
            <h3 class="yaml-editor-title">Active policy file</h3>
            <p class="model-io-hint">
              This policy file defines the active rules. Edit it, validate it,
              then save. Saving shows a diff before anything is applied.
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
        ${disclose(this._showSimulation, () => html`<policy-simulator .draftYaml=${this._yamlDraft}></policy-simulator>`)}
        ${
          // An empty editor would read as an empty policy. When the export
          // failed and nothing has been typed, say so and offer a retry.
          this._yamlUnavailable
            ? html`<div
                class="yaml-load-error"
                role="alert"
                data-testid="policy-yaml-load-error"
              >
                <span>Could not load the current policy file.</span>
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
                label="Policy file"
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
            servers, approval routes, tool rules, and model I/O rules.
          </p>
          <pre
            style="background: var(--sl-color-neutral-100); padding: var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); font-size: var(--sl-font-size-small); overflow-x: auto;"
          ><code>version: "1.0"
metadata:
  name: "Production Safeguards"
  description: "Safety rules for production environment"

approval_routes:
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
                        approval routes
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
          Create a snapshot of your current policy file. You can rollback to
          this version later if needed.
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
                            your current policy file with the snapshot from
                            version ${this._versionToRollback.version_number}.
                            This action cannot be automatically undone.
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
        label="Preview policy file changes"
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
                  this._diffResult.warnings?.length
                    ? html`<sl-alert
                        variant="warning"
                        open
                        style="margin-bottom: var(--sl-spacing-medium);"
                      >
                        <strong>Policy warnings</strong>
                        <ul>
                          ${this._diffResult.warnings.map((message) => html`<li>${message}</li>`)}
                        </ul>
                      </sl-alert>`
                    : nothing
                }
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
    if (name === 'tools-seen' && !this._registryLoading)
      void this._loadRegistry();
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

  private get coverageSession(): ConsoleSession | undefined {
    const session = currentConsoleSession();
    return session?.enabled &&
      isNewConsole() &&
      !this._yamlDirty &&
      new URLSearchParams(location.search).get('editor') === 'advanced'
      ? session
      : undefined;
  }

  private coverageHeader(session: ConsoleSession): unknown {
    const actions = html`
      <sl-menu-item
        ?disabled=${this._loading || (!this.proposing && !this._canManagePolicies)}
        @click=${(event: Event) => this.openEditor(event.currentTarget as HTMLElement, null)}
        >${this.proposing ? 'Propose rule' : 'Add rule'}</sl-menu-item
      >
      <sl-menu-item ?disabled=${this._isUploading} @click=${this._triggerImport}
        >Import YAML</sl-menu-item
      >
      <sl-menu-item ?disabled=${this._isExporting} @click=${this.exportPolicies}
        >Export YAML</sl-menu-item
      >
    `;
    return html`<div class="coverage-header">
      <div class="page">
        <div class="page-top">
          ${pageCrumb([{ label: 'Rules', href: '/console/rules' }], 'Model rules and server coverage')}
          <header class="page-head">
            <div>
              <h1 tabindex="-1">Model rules and server coverage</h1>
              <div class="page-state">
                Check tool calls and model input and output.
              </div>
            </div>
            <div class="page-actions">
              ${rulesMore(session.permissions, capabilitiesOf(this._features), this._features.preloop_agent === true, actions)}
              ${this.canDescribe ? html`<sl-button id="generate-policy" size="small" variant="primary" ?disabled=${this._loading} @click=${this._openGenerateDialog}>Describe a change</sl-button>` : nothing}
            </div>
          </header>
        </div>
        ${this._workflowLookupFailed ? html`<p role="status">Approval routes are unavailable. Reload to check routing.</p>` : nothing}
      </div>
    </div>`;
  }

  private proposals(): unknown {
    if (!this._canReadPolicies) return nothing;
    const prefix = proposalPrefix(this._ruleQuery);
    return keyed(
      currentConsoleSession()?.cache,
      keyed(
        JSON.stringify([this._canManagePolicies, prefix]),
        html`<policy-proposals
          .prefix=${prefix}
          .mine=${!this._canManagePolicies}
          @policy-applied=${() => this.loadData()}
        ></policy-proposals>`
      )
    );
  }
  private classicTabs(): unknown {
    return html`
      <sl-tab-group
        ?page-tabs=${isNewConsole()}
        @sl-tab-show=${this._handleTabShow}
      >
        <sl-tab slot="nav" panel="rules" ?active=${this._activeTab === 'rules'}>
          Rules
        </sl-tab>
        <sl-tab slot="nav" panel="files" ?active=${this._activeTab === 'files'}>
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
                AI usage rules
              </sl-tab>`
            : ''
        }

        <sl-tab
          slot="nav"
          panel="tools-seen"
          ?active=${this._activeTab === 'tools-seen'}
          >Tools seen</sl-tab
        >
        ${
          this._loading
            ? html`<sl-tab-panel name=${this._activeTab}
                ><sl-skeleton effect="none"></sl-skeleton
              ></sl-tab-panel>`
            : html`
                <sl-tab-panel name="tools-seen"
                  >${this._activeTab === 'tools-seen' ? this._renderRegistry() : nothing}</sl-tab-panel
                >
                <sl-tab-panel name="rules">
                  ${this.proposals()}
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
                          .routes=${this._tools}
                          .tools=${[...new Set(this._tools.map((tool) => tool.name))]}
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
              `
        }</sl-tab-group
      >
    `;
  }

  private classicHeader(): unknown {
    return html`
      <view-header
        headerText="Rules"
        description=${
          this._activeTab === 'governance' &&
          hasCapability(this._features, 'governance_review')
            ? 'The weekly review checks sessions against these rules. It reports findings without blocking work.'
            : 'Instance rules for tool calls and model input and output. Unlisted MCP tools follow the rule defaults.'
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
                  ?disabled=${this._loading || !this.canDescribe}
                  title=${this.describeHelp}
                  aria-description=${this.describeHelp}
                  id="generate-policy"
                  @click=${this._openGenerateDialog}
                >
                  <sl-icon slot="prefix" name="magic"></sl-icon>
                  Describe a change
                </sl-button>
                <sl-button
                  size="small"
                  ?disabled=${this._loading || (!this.proposing && !this._canManageTools && !this._canManagePolicies)}
                  @click=${(event: Event) => openRuleEditor(event.currentTarget as HTMLElement)}
                >
                  <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                  ${this.proposing ? 'Propose rule' : 'Add rule'}
                </sl-button>
                <sl-tooltip content="Apply a policy file, with a diff first">
                  <sl-button
                    size="small"
                    ?loading=${this._isUploading}
                    @click=${this._triggerImport}
                  >
                    <sl-icon slot="prefix" name="upload"></sl-icon>
                    Import YAML
                  </sl-button>
                </sl-tooltip>
                <sl-tooltip content="Download the active policy file">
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
      ${isNewConsole() && new URLSearchParams(window.location.search).get('weekly') === 'unavailable' ? html`<p role="status">Weekly review is unavailable on this account. You can still check your rules here.</p>` : nothing}
      ${isNewConsole() && this._features?.preloop_agent === true ? html`<sl-button variant="text" href="/console/rules/edit?builtin=preloop_agent">Preloop agent · Built-in rule</sl-button>` : nothing}
    `;
  }

  render() {
    if (this.resolvingRules)
      return html`<sl-skeleton effect="none"></sl-skeleton>`;
    // A denied outlet hides its slot but leaves its child connected.
    if (this.shell?.canReadPolicies === false) return nothing;
    if (this.rulesSession && this._activeTab !== 'rules')
      return html`<rule-panels
        .session=${this.rulesSession}
        .address=${this.rulesAddress}
        .panel=${this._activeTab}
      ></rule-panels>`;
    if (
      this.rulesSession &&
      new URL(this.rulesAddress).searchParams.get('discovery') === '1'
    )
      return html`<discovery-rule-form
        .session=${this.rulesSession}
      ></discovery-rule-form>`;
    if (this.rulesSession)
      return html`<rule-directory
        .session=${this.rulesSession}
        .address=${this.rulesAddress}
      ></rule-directory>`;
    if (this._permissionDenied) {
      return html`<permission-denied
        required-permission="view_policies"
      ></permission-denied>`;
    }
    const advanced = this.coverageSession;
    if (advanced?.cache.disposed) return nothing;
    return html`
      ${advanced ? this.coverageHeader(advanced) : this.classicHeader()}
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
              ? advanced
                ? html`<sl-skeleton effect="none"></sl-skeleton>`
                : this.classicTabs()
              : html`
                  ${advanced ? html` ${this.proposals()}${this.renderRulesTab(true)}` : this.classicTabs()}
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
                    .proposalOnly=${!this._canManagePolicies}
                    .currentYaml=${this._canManagePolicies ? this._currentExportYaml : ''}
                    .workflows=${this._canManagePolicies ? this._approvalPolicies : []}
                    @policy-saved=${this._closeGenerateDialog}
                    @closed=${this._closeGenerateDialog}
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
