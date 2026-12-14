import '../../components/flow-review-grant';
import '../../components/flow-conversation-list';
import '../../components/flow-ci-health-card';
import {
  conversationLabel,
  conversationRequest,
  type FlowConversation,
} from '../../utils/flow-conversations';
import { openTalkWindow } from '../../utils/talk-window';
import { failureStreak } from '../../utils/failure-streak';
import {
  failureCategoryLabel,
  failureCategoryTooltip,
} from '../../utils/failure-category';
import { REST_API_PREFIX } from '../../api-path';
import { formatUsd, formatUsdExact } from '../../utils/money';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import { Router, type RouterCommands, type RouterLocation } from '../../router';
import type { PreloopFlowForm } from '../../components/preloop-flow-form';
import {
  getFlow,
  getFlowExecutions,
  createFlow,
  updateFlow,
  FlowRevisionConflictError,
  rotateFlowWebhookSecret,
  deleteFlow,
  getTrackers,
  getAIModels,
  listOrganizations,
  listProjects,
  getAllTools,
  getMCPServers,
  getAccountAgents,
  previewFlowSchedule,
} from '../../api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  parseUTCDate,
  formatLocalDateTime,
  formatRelativeTime,
} from '../../utils/date';
import { executionDurationText } from '../../utils/execution';
import {
  executionStatusLabel,
  renderPrecheckSkipLine,
  executionStatusVariant,
} from '../../utils/execution-presentation';
import { flowTriggerSummary } from '../../utils/flow-trigger';
import { governorHeldLine } from '../../utils/flow-governor';
import { flowRuntimeLabel } from '../../utils/flow-runtime';
import {
  executionSubjectCss,
  renderExecutionSubject,
} from '../../utils/execution-subject';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/radio-group/radio-group.js';
import '@shoelace-style/shoelace/dist/components/radio/radio.js';
import '../../components/flow-governance-card';
import '../../components/flow-platform-review-card';
import { hasPermission } from '../../permissions';
import '../../components/preloop-flow-form';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '../../components/icon-selector.ts';
import '../../components/resource-actions.ts';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor } from '../../actions';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  getTrackerEventOptions,
  trackerHasIssuePriority,
  trackerHasMilestones,
} from '../../constants/tracker-event-types';
import type { Flow } from '../../types';
import { consoleDialogStyles } from '../../styles/console-dialog';
import '../../components/capability-extension';
import '../../components/view-header';

/**
 * Runtime ids as the product spells them.
 *
 * The flow form offers "Codex CLI", "Gemini CLI" and "OpenCode"; the detail
 * page printed the stored id ("opencode"), so the page that creates a flow
 * and the page that shows it named the same runtime differently. Unknown ids
 * fall back to the shared agent-kind table, then to the id itself, which is
 * still more use than an empty chip.
 */
/**
 * The reference lists the detail page loads next to the flow, in the order
 * the warning names them. Each is fetched (and retried) on its own, so one
 * list that is down does not blank the others or force a full reload.
 */
const REFERENCE_LISTS = [
  'trackers',
  'models',
  'tools',
  'mcpServers',
  'organizations',
  'projects',
] as const;

type ReferenceList = (typeof REFERENCE_LISTS)[number];

const REFERENCE_LIST_LABELS: Record<ReferenceList, string> = {
  trackers: 'trackers',
  models: 'models',
  tools: 'tools',
  mcpServers: 'MCP servers',
  organizations: 'organizations',
  projects: 'projects',
};

const REFERENCE_LIST_FETCHERS: Record<ReferenceList, () => Promise<any[]>> = {
  trackers: () => getTrackers(),
  models: () => getAIModels(),
  tools: () => getAllTools(),
  mcpServers: () => getMCPServers(),
  organizations: () => listOrganizations(),
  projects: () => listProjects(),
};

/** "Trackers", "Trackers and projects", "Trackers, models and projects". */
export function referenceListsSentence(
  lists: readonly ReferenceList[]
): string {
  const labels = lists.map((list) => REFERENCE_LIST_LABELS[list]);
  const joined =
    labels.length <= 1
      ? labels.join('')
      : `${labels.slice(0, -1).join(', ')} and ${labels[labels.length - 1]}`;
  return joined.charAt(0).toUpperCase() + joined.slice(1);
}

export { flowRuntimeLabel } from '../../utils/flow-runtime';

/** "2m 40s", "45s", "1h 05m" for an average run time. */
function flowDurationText(ms: number): string {
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`;
}

/** Non-blocking advice returned with a saved flow (`config_warnings`). */
interface FlowConfigWarning {
  code: string;
  message: string;
  ai_model_id?: string | null;
  docs_url?: string | null;
}

/** Execution statuses after which a hosted conversation cannot be live. */
const TERMINAL_EXECUTION_STATUSES = new Set([
  'SUCCEEDED',
  'COMPLETED',
  'FAILED',
  'ERROR',
  'STOPPED',
  'CANCELLED',
  'ABORTED',
  'TIMEOUT',
  'TIMED_OUT',
  'SKIPPED',
]);

@customElement('flow-view')
export class FlowView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  private initialized = false;
  private _formInstanceId = 0;
  private _routeSearch = '';

  onBeforeEnter(location: any) {
    const nextFlowId = location.params.flowId as string | undefined;
    const nextSearch = location.search || '';
    const nextIsEditing =
      new URLSearchParams(nextSearch).get('edit') === 'true';
    const changed =
      this.flowId !== nextFlowId ||
      this._routeSearch !== nextSearch ||
      this.isEditing !== nextIsEditing;

    this.flowId = nextFlowId;
    this._routeSearch = nextSearch;
    this.isEditing = nextIsEditing;

    if (this.initialized && changed) {
      void this.loadFlowData(new URLSearchParams(nextSearch));
    }
  }

  static styles = [
    tableScrollStyles,
    [
      consoleDialogStyles,
      unsafeCSS(consoleStyles),
      unsafeCSS(executionSubjectCss),
      css`
        /* No page geometry here: the shell owns the width and the side inset
         (styles/console-styles.css, "The page box"). */
        :host {
          display: block;
        }
        /* Named for a screen reader where a heading already says what it is. */
        .sr-label::part(form-control-label) {
          position: absolute;
          width: 1px;
          height: 1px;
          padding: 0;
          margin: -1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
          border: 0;
        }
        /* One hairline row of facts above the runs, as on the execution
         page: label-free, meta ink, numbers tabular. */
        .flow-summary-strip {
          align-items: baseline;
          border-bottom: 1px solid var(--console-hairline);
          color: var(--sl-color-neutral-700);
          display: flex;
          flex-wrap: wrap;
          font-size: var(--console-text-body);
          font-variant-numeric: tabular-nums;
          gap: var(--sl-spacing-x-small);
          margin-bottom: var(--sl-spacing-medium);
          padding-bottom: var(--sl-spacing-small);
        }
        .flow-summary-strip .strip-sep {
          color: var(--console-meta-color);
        }
        .flow-summary-strip .strip-sample {
          color: var(--console-meta-color);
        }
        /* The subject column takes the slack: fixed layout plus a zero max
         width makes the cell shrink to its share and ellipsise inside it,
         instead of a long repo name widening the whole table. */
        .executions-table {
          table-layout: fixed;
        }
        /* Fixed layout with no widths split the table in four equal
         columns, so the subject truncated beside hundreds of empty pixels.
         The short columns get what their content needs; Subject takes the
         rest. */
        .executions-table .col-status {
          width: 112px;
        }
        .executions-table .col-started {
          width: 96px;
        }
        .executions-table .col-duration {
          width: 104px;
        }
        .executions-table .subject-cell {
          max-width: 0;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        /* The details grid: label column in the meta register (no colons, no
         bold), value column carrying the facts. This was the only place in
         the console that wrote "Name:" in bold. */
        .detail-grid {
          display: grid;
          grid-template-columns: 150px 1fr;
          gap: var(--sl-spacing-medium);
          align-items: baseline;
        }
        .detail-label {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .execution-row {
          cursor: pointer;
        }
        .row-link {
          color: var(--console-link-color);
          text-decoration: none;
        }
        .row-link:hover,
        .row-link:focus-visible {
          text-decoration: underline;
        }
        /* The way out of the ten rows, on its own hairline. */
        .all-executions {
          border-top: 1px solid var(--console-hairline);
          display: block;
          margin-top: var(--sl-spacing-small);
          padding-top: var(--sl-spacing-small);
        }
        .all-executions a {
          color: var(--console-link-color);
          font-size: var(--console-text-meta);
          text-decoration: none;
        }
        .all-executions a:hover,
        .all-executions a:focus-visible {
          text-decoration: underline;
        }
        /* Flow-specific styles */
        .form-grid {
          display: grid;
          grid-template-columns: 1fr 1fr;
          gap: var(--sl-spacing-large);
        }
        sl-card {
          width: 100%;
        }
        sl-card::part(base) {
          gap: var(--sl-spacing-large);
        }
        form {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-large);
        }
        sl-input,
        sl-textarea,
        sl-select {
          margin-bottom: var(--sl-spacing-medium);
        }
        sl-input:last-child,
        sl-textarea:last-child,
        sl-select:last-child {
          margin-bottom: 0;
        }

        pre.prompt-template {
          white-space: pre-wrap;
          word-wrap: break-word;
          font-family: var(--sl-font-mono);
          font-size: var(--sl-font-size-small);
          line-height: 1.5;
          padding: var(--sl-spacing-medium);
          border-radius: var(--sl-border-radius-medium);
          background: var(--console-page);
          margin: 0;
        }
        /* #1692: the prompt shows its first 10 lines until expanded. */
        pre.prompt-template.collapsed {
          /* content-box: max-height excludes the padding, so this is
             exactly ten 1.5em lines (it was 10 + padding = ~11.5 lines). */
          box-sizing: content-box;
          max-height: calc(10 * 1.5em);
          overflow: hidden;
        }
        .prompt-toggle {
          margin-top: var(--sl-spacing-x-small);
        }

        sl-textarea.prompt {
          max-height: 50rem;
          overflow: auto;
        }

        .creation-mode-toggle {
          margin-bottom: var(--sl-spacing-large);
          padding: var(--sl-spacing-medium);
          background: var(--sl-color-neutral-50);
          border-radius: 8px;
          border: 1px solid var(--sl-color-neutral-200);
        }
        .creation-mode-toggle h3 {
          margin: 0 0 var(--sl-spacing-small) 0;
          font-size: 1rem;
        }
        .preset-card {
          cursor: pointer;
          transition:
            transform 0.2s ease,
            box-shadow 0.2s ease;
        }
        .preset-card:hover {
          transform: translateY(-2px);
          box-shadow: var(--sl-shadow-large);
        }

        div[slot='header'] > sl-icon {
          margin-bottom: -2px;
        }
      `,
    ],
  ];

  @property()
  flowId?: string;

  @state()
  private flow: Flow = {
    name: '',
    agent_type: 'codex',
    allowed_mcp_servers: [],
    allowed_mcp_tools: [],
    is_enabled: true,
  };

  /** Whether the prompt template card shows the whole prompt (#1692). */
  @state() private promptExpanded = false;
  @state() private longRunningAgents: any[] = [];
  /** Whether `longRunningAgents` is the server's answer, not a fallback. */
  private agentsLoaded = false;
  @state() private flowExecutionPath: 'ephemeral' | 'persistent' = 'ephemeral';
  @state() private targetAgentId = '';
  @state() private sourcePresetId?: string;

  @state()
  private isNew = true;

  @state()
  private isEditing = false;

  /** Whether the viewer may edit flows; gates the posting card's controls. */
  @state()
  private canEditFlows = false;

  @state()
  private newWebhookSecret: string | null = null;

  @state()
  private rotatingWebhookSecret = false;

  @state()
  private flowReady = false;

  /**
   * Why the flow itself could not be loaded (deleted, no access, server
   * error). Set instead of leaving the page on an endless spinner.
   */
  @state()
  private loadError: string | null = null;

  /** The reference lists that failed to load for the detail page. */
  @state()
  private referenceListsFailed: ReferenceList[] = [];

  @state()
  private retryingReferenceLists = false;

  @state() private governanceOpened = false;

  @state()
  private trackers: any[] = [];

  @state()
  private models: any[] = [];

  @state()
  private mcpServers: any[] = [];

  @state()
  private availableTools: any[] = [];

  @state()
  private organizations: any[] = [];

  @state()
  private projects: any[] = [];

  @state()
  private recentExecutions: any[] = [];

  /**
   * Interactive conversations by the execution that hosts them, so a live
   * conversation's row says what it is instead of a bare "Running".
   */
  @state()
  private conversationsByExecution = new Map<string, FlowConversation>();

  @state()
  private isAdmin = false;

  @state()
  private triggerType: 'webhook' | 'tracker' | 'schedule' = 'webhook';

  /** Next run times (ISO strings) for schedule-triggered flows. */
  @state()
  private scheduleNextRuns: string[] = [];

  @state()
  private isPollingOrganizations = false;

  @state()
  private isPollingProjects = false;

  @state()
  private showTestRunModal = false;

  @state() private showConversationStart = false;
  @state() private conversationFirstMessage = '';
  @state() private startingConversation = false;
  private conversationStartRequest: {
    flowId: string;
    request_id: string;
    message: string;
  } | null = null;

  @state()
  private _loadingReferenceData = false;

  @state()
  private formError: string | null = null;

  @state()
  private testRunPlaceholders: Record<string, string> = {};

  private organizationPollingInterval?: number;
  private projectPollingInterval?: number;
  private unsubscribe?: () => void;

  disconnectedCallback() {
    super.disconnectedCallback();
    this.newWebhookSecret = null;
    ++this.flowLoadGeneration;
    // Clean up polling intervals
    if (this.organizationPollingInterval) {
      clearInterval(this.organizationPollingInterval);
    }
    if (this.projectPollingInterval) {
      clearInterval(this.projectPollingInterval);
    }
    // Disconnect from WebSocket
    this.unsubscribe?.();
  }

  async connectedCallback() {
    super.connectedCallback();

    void (async () => {
      try {
        const { getUserProfile } = await import('../../api');
        const currentUser = await getUserProfile();
        this.isAdmin = currentUser.is_superuser || false;
        this.canEditFlows = hasPermission(
          currentUser.permissions,
          'edit_flows'
        );
      } catch (error) {
        console.error('Failed to get current user:', error);
        this.isAdmin = false;
      }
    })();

    if (!this.initialized) {
      this.initialized = true;
      const urlParams = new URLSearchParams(window.location.search);
      this.isEditing = urlParams.get('edit') === 'true';
      this._routeSearch = window.location.search || '';
      await this.loadFlowData(urlParams);
    }
  }

  private flowLoadGeneration = 0;

  private async loadFlowData(urlParams: URLSearchParams) {
    const generation = ++this.flowLoadGeneration;
    this.newWebhookSecret = null;
    this.agentsLoaded = false;
    this.flowReady = false;
    this.loadError = null;
    this.referenceListsFailed = [];
    this.governanceOpened = false;
    this._formInstanceId += 1;

    const presetId = urlParams.get('preset_id');

    if (this.flowId) {
      this.isNew = false;
      let flow: Flow;
      try {
        flow = await getFlow(this.flowId);
      } catch (error) {
        if (generation !== this.flowLoadGeneration) return;
        // A deleted flow, a stale link, no access or a server error: say so
        // and offer a way back instead of spinning forever.
        this.loadError =
          error instanceof Error && error.message
            ? error.message
            : 'The flow could not be loaded.';
        this.flowReady = true;
        return;
      }
      if (generation !== this.flowLoadGeneration) return;
      this.flow = flow;
      if (!this.isEditing) this.flowReady = true;

      this.triggerType =
        this.flow.trigger_event_source === 'webhook'
          ? 'webhook'
          : this.flow.trigger_event_source === 'schedule'
            ? 'schedule'
            : 'tracker';

      void this.loadScheduleNextRuns();

      void getFlowExecutions({ flowId: this.flowId, limit: 10 })
        .then((executions) => {
          if (generation !== this.flowLoadGeneration) return;
          this.recentExecutions = executions
            .sort(
              (a: any, b: any) =>
                parseUTCDate(b.start_time).getTime() -
                parseUTCDate(a.start_time).getTime()
            )
            .slice(0, 10);
        })
        .catch((error) =>
          console.error('Failed to load recent flow executions:', error)
        );
      void this.loadExecutionConversations(generation);

      this._loadingReferenceData = true;
      try {
        // Tools and MCP servers only feed the editor.
        if (!this.isEditing) {
          this.availableTools = [];
          this.mcpServers = [];
        }
        const failed = await this.loadReferenceLists(
          REFERENCE_LISTS.filter(
            (list) =>
              this.isEditing || (list !== 'tools' && list !== 'mcpServers')
          ),
          generation
        );
        if (generation !== this.flowLoadGeneration) return;
        this.referenceListsFailed = failed;
      } finally {
        this._loadingReferenceData = false;
      }

      if (this.triggerType === 'tracker' && this.flow.trigger_event_source) {
        const trackerOrgs = (this.organizations || []).filter(
          (org: any) => org.tracker_id === this.flow.trigger_event_source
        );
        if (trackerOrgs.length === 0 && this.flow.trigger_organization_id) {
          this.startPollingOrganizations(this.flow.trigger_event_source);
        }

        if (this.flow.trigger_organization_id) {
          const orgProjects = (this.projects || []).filter(
            (proj: any) =>
              proj.organization_id === this.flow.trigger_organization_id
          );
          if (
            orgProjects.length === 0 &&
            this.flow.trigger_project_ids?.length
          ) {
            this.startPollingProjects(this.flow.trigger_organization_id);
          }
        }
      }

      if (!this.flow.allowed_mcp_servers?.includes('preloop-mcp')) {
        this.flow.allowed_mcp_servers = ['preloop-mcp'];
      }

      this.connectToFlowUpdates();
    } else {
      this.isNew = true;
      this.flow = {
        name: '',
        agent_type: 'codex',
        allowed_mcp_servers: ['preloop-mcp'],
        allowed_mcp_tools: [],
      };
    }

    if (!this.isEditing && !this.isNew) return;
    try {
      const agentsRes = await getAccountAgents({ limit: 100 });
      if (generation !== this.flowLoadGeneration) return;
      this.longRunningAgents = agentsRes.items || [];
      this.agentsLoaded = true;

      if (this.flow && this.flow.agent_config) {
        const cfg =
          typeof this.flow.agent_config === 'string'
            ? JSON.parse(this.flow.agent_config)
            : this.flow.agent_config;
        if (cfg && cfg.execution_path === 'persistent') {
          this.flowExecutionPath = 'persistent';
          this.targetAgentId = cfg.target_agent_id || '';
        }
      }
    } catch (e) {
      console.error('Failed to load long-running agents', e);
    } finally {
      if (generation === this.flowLoadGeneration) this.flowReady = true;
    }

    if (presetId) {
      // preset handling remains in preloop-flow-form loadReferenceData
    }
  }

  private connectToFlowUpdates() {
    // Connect to WebSocket for real-time flow execution updates
    this.unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message) => {
        // If this is an execution_started event for our flow, add it to recent executions
        if (
          message.type === 'execution_started' &&
          message.flow_id === this.flowId
        ) {
          // Create a new execution object from the update
          const newExecution = {
            id: message.execution_id,
            flow_id: message.flow_id,
            status: message.payload.status || 'PENDING',
            start_time: message.timestamp,
            flow_name: message.payload.flow_name,
          };

          // Add to the beginning of recent executions
          this.recentExecutions = [
            newExecution,
            ...this.recentExecutions,
          ].slice(0, 10);
          // A conversation's execution is created after its start returns.
          void this.loadExecutionConversations(this.flowLoadGeneration);
        }

        // If this is a status update for an execution we're showing, update it
        if (message.type === 'status_update' && message.execution_id) {
          const executionIndex = this.recentExecutions.findIndex(
            (exec: any) => exec.id === message.execution_id
          );
          if (executionIndex !== -1) {
            // Update the execution status
            // The hosted conversation moved too; refresh its chip.
            if (this.conversationsByExecution.has(message.execution_id))
              void this.loadExecutionConversations(this.flowLoadGeneration);
            const updatedExecution = {
              ...this.recentExecutions[executionIndex],
              status: message.payload.status,
              end_time: message.payload.end_time,
            };
            this.recentExecutions = [
              ...this.recentExecutions.slice(0, executionIndex),
              updatedExecution,
              ...this.recentExecutions.slice(executionIndex + 1),
            ];
          }
        }
      }
    );
  }

  /**
   * What this flow offers, from the one registry the flows list reads
   * (`src/actions/flow-actions.ts`).
   *
   * The page used to name the same two actions `edit-flow` and `test-run`
   * where the list said `edit` and `run-now` ("Test Run" was the worst of the
   * two: it suggests a rehearsal, and it starts a real run that spends real
   * money), and it could not delete the flow it was showing.
   */
  private getFlowActions(): ResourceAction[] {
    return actionsFor(
      'flow',
      {
        id: this.flowId || '',
        name: this.flow?.name,
        is_enabled: !!this.flow?.is_enabled,
        ci_only: this.isCiOnlyReview,
      },
      {
        onRun: () => void this.testRun(),
        onToggleEnabled: () => void this.toggleFlowEnabled(),
        onDelete: () => void this.deleteFlow(),
      }
    );
  }

  /** Deletes the flow this page is showing, then goes back to the list. */
  private async deleteFlow(): Promise<void> {
    if (!this.flowId) return;
    const confirmed = await confirmDialog({
      title: 'Delete flow',
      message: `Delete "${this.flow?.name || 'this flow'}"?`,
      detail:
        'The flow and its trigger stop immediately. Its executions, logs and artifacts are deleted too. This cannot be undone.',
      confirmLabel: 'Delete flow',
      variant: 'danger',
    });
    if (!confirmed) return;
    try {
      await deleteFlow(this.flowId);
      showToast(`Deleted ${this.flow?.name || 'the flow'}.`, 'success');
      Router.go('/console/flows');
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not delete the flow. Try again.',
        'danger'
      );
    }
  }

  /**
   * The token, turn and USD ceilings a run of this flow is held to, with the
   * ones the flow did not set marked as defaults, so an operator can see the
   * numbers that will stop a run before one does.
   */
  private renderRunLimits() {
    if (!this.flow) return nothing;
    // No ceilings is a real state now (no built-in defaults): say so.
    const limits = this.flow.effective_limits || {};
    const parts: Array<{ text: string; title: string; source: string }> = [];
    const tokens = limits.max_total_tokens;
    if (tokens) {
      parts.push({
        text: `${formatCount(tokens.value)} tokens`,
        title: `${formatCountExact(tokens.value)} tokens`,
        source: tokens.source,
      });
    }
    const turns = limits.max_turns;
    if (turns) {
      parts.push({
        text: `${formatCount(turns.value)} turns`,
        title: `${formatCountExact(turns.value)} turns`,
        source: turns.source,
      });
    }
    const usd = limits.max_usd;
    if (usd) {
      parts.push({
        text: `${formatUsd(usd.value)} est.`,
        title: formatUsdExact(usd.value),
        source: usd.source,
      });
    }
    const sourceLabel: Record<string, string> = {
      default: 'default',
      environment: 'instance default',
    };
    return html`
      <span class="detail-label">Run limits</span>
      <span data-run-limits>
        ${
          parts.length
            ? parts.map(
                (part, index) =>
                  html`${index ? ' · ' : ''}<span title=${part.title}
                      >${part.text}</span
                    >${
                      sourceLabel[part.source]
                        ? html` <span class="meta"
                            >(${sourceLabel[part.source]})</span
                          >`
                        : ''
                    }`
              )
            : html`None.
                <span class="meta" data-run-limits-hint
                  >Edit the flow and set a spend or model-call limit under
                  Advanced limits to bound each run.</span
                >`
        }
      </span>
    `;
  }

  private renderPublicationPolicy() {
    const policy = this.flow?.effective_publication_policy;
    if (!policy || policy.mode === 'disabled') return '';
    const labels = {
      ungated: 'No verification gate',
      sandbox_gated: 'Checks in agent sandbox',
      isolated: 'Isolated verification configured',
      blocked: 'Publication configuration blocked',
    };
    return html`
      <sl-card data-publication-policy>
        <div slot="header">Publication policy</div>
        <strong>${labels[policy.mode] ?? 'Publication policy'}</strong>
        <p>${policy.reason}</p>
        ${
          policy.configured_check_ids.length
            ? html`<p>
                Configured checks: ${policy.configured_check_ids.join(', ')}
              </p>`
            : ''
        }
        ${
          policy.blockers.length
            ? html`<p>Resolve: ${policy.blockers.join(', ')}</p>`
            : ''
        }
        ${
          policy.runtime_validation_required
            ? html`<p>
                Each execution must validate authorization and pass checks on
                its final commit.
              </p>`
            : ''
        }
      </sl-card>
    `;
  }

  private get isCiOnlyReview(): boolean {
    return this.flow?.git_clone_config?.publication_mode === 'read_only';
  }

  /** "Post review on the pull request", for read-only review flows only. */
  private renderPlatformReviewCard() {
    if (!this.isCiOnlyReview) {
      return '';
    }
    return html`<flow-platform-review-card
      .flow=${this.flow}
      .editable=${this.canEditFlows}
      @flow-updated=${(e: CustomEvent) => {
        this.flow = { ...this.flow, ...e.detail.flow };
      }}
    ></flow-platform-review-card>`;
  }

  render() {
    if (!this.flowReady) {
      return html`
        <div
          style="display: flex; justify-content: center; padding: var(--sl-spacing-2x-large);"
        >
          <sl-spinner style="font-size: 2rem;"></sl-spinner>
        </div>
      `;
    }

    if (this.loadError) {
      return this.renderLoadError(this.loadError);
    }

    if (!this.isNew && !this.isEditing) {
      // View mode - show flow details
      return this.renderFlowDetails();
    }

    // Edit/Create mode - show form
    return html`
      <view-header
        headerText="${this.isNew ? 'Create flow' : 'Edit flow'}"
        width="wide"
      >
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href="/console/flows"
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to flows
          </sl-button>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${this.isNew ? '' : this.renderConfigWarnings()} ${this.renderForm()}
          ${this.isNew ? '' : this.renderGovernanceCard()}
        </div>
      </div>
    `;
  }

  /**
   * Fetch the given reference lists side by side, keeping each list that
   * loads. Returns the lists that failed, in warning order. Nothing is
   * assigned once a newer load has started.
   */
  private async loadReferenceLists(
    lists: readonly ReferenceList[],
    generation: number
  ): Promise<ReferenceList[]> {
    const failed = new Set<ReferenceList>();
    await Promise.all(
      lists.map(async (list) => {
        try {
          const items = await REFERENCE_LIST_FETCHERS[list]();
          if (generation === this.flowLoadGeneration) {
            this.assignReferenceList(list, items);
          }
        } catch (error) {
          console.error(
            `Failed to load ${REFERENCE_LIST_LABELS[list]} for the flow page:`,
            error
          );
          failed.add(list);
        }
      })
    );
    return REFERENCE_LISTS.filter((list) => failed.has(list));
  }

  private assignReferenceList(list: ReferenceList, items: any[]): void {
    switch (list) {
      case 'trackers':
        this.trackers = items;
        break;
      case 'models':
        this.models = items;
        break;
      case 'tools':
        this.availableTools = items;
        break;
      case 'mcpServers':
        this.mcpServers = items;
        break;
      case 'organizations':
        this.organizations = items;
        break;
      case 'projects':
        this.projects = items;
        break;
    }
  }

  /**
   * Retry only the reference lists that failed. Reloading the whole page
   * would refetch the flow and every list that already loaded.
   */
  private async retryReferenceLists(): Promise<void> {
    if (this.retryingReferenceLists) return;
    const generation = this.flowLoadGeneration;
    this.retryingReferenceLists = true;
    try {
      const failed = await this.loadReferenceLists(
        this.referenceListsFailed,
        generation
      );
      if (generation === this.flowLoadGeneration) {
        this.referenceListsFailed = failed;
      }
    } finally {
      this.retryingReferenceLists = false;
    }
  }

  /** Reloads the flow and its reference data after a failed load. */
  private retryLoad = () => {
    void this.loadFlowData(new URLSearchParams(window.location.search));
  };

  /** The page shown when the flow itself could not be loaded. */
  private renderLoadError(message: string) {
    return html`
      <view-header headerText="Flow" width="wide">
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href="/console/flows"
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to flows
          </sl-button>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          <sl-alert variant="danger" open role="alert" data-flow-load-error>
            <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
            <strong>Could not load this flow</strong><br />
            ${message}
            <div style="margin-top: var(--sl-spacing-small);">
              <sl-button size="small" @click=${this.retryLoad}>
                <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
                Try again
              </sl-button>
            </div>
          </sl-alert>
        </div>
      </div>
    `;
  }

  /**
   * "Failing since": the newest runs failed in a row. Said here because the
   * tracker can pass its own connection check while every run of this flow
   * fails to clone from it, and a list of red pills does not say since when.
   */
  private renderFailingSince() {
    const streak = failureStreak(this.recentExecutions);
    if (!streak) return nothing;
    // Only the last 10 runs are loaded: when all of them failed the streak
    // may be longer, so neither the count nor the date is claimed exact.
    const atLeast =
      streak.count >= this.recentExecutions.length && streak.count >= 10;
    const cause = streak.category
      ? html` with <strong>${failureCategoryLabel(streak.category)}</strong>`
      : nothing;
    const since = streak.since
      ? html`, failing since ${atLeast ? 'at least ' : ''}
          <span title=${formatLocalDateTime(streak.since)}
            >${formatRelativeTime(streak.since)}</span
          >`
      : nothing;
    const hint = streak.category
      ? failureCategoryTooltip(streak.category)
      : 'Open the newest run for the error.';
    return html`
      <sl-alert variant="danger" open data-testid="flow-failing-since">
        <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
        ${
          atLeast
            ? `At least the last ${streak.count} runs failed`
            : `The last ${streak.count} runs failed`
        }${cause}${since}.
        ${hint}
      </sl-alert>
    `;
  }

  /**
   * Non-blocking advice the server returned with the saved flow, for example
   * a structured result on an OpenRouter model with no provider preference.
   */
  private renderConfigWarnings() {
    const warnings: FlowConfigWarning[] = Array.isArray(
      (this.flow as any)?.config_warnings
    )
      ? (this.flow as any).config_warnings
      : [];
    if (warnings.length === 0) return nothing;
    return html`${warnings.map(
      (warning) => html`
        <sl-alert
          variant="warning"
          open
          data-testid="flow-config-warning"
          data-code=${warning.code}
        >
          <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
          ${warning.message}
          ${
            warning.docs_url
              ? html`<a
                  href=${warning.docs_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  >Structured results and upstream providers</a
                >`
              : nothing
          }
        </sl-alert>
      `
    )}`;
  }

  /** Inline warning naming the reference lists that could not be loaded. */
  private renderReferenceDataWarning() {
    if (this.referenceListsFailed.length === 0) return nothing;
    const lists = referenceListsSentence(this.referenceListsFailed);
    return html`
      <sl-alert variant="warning" open data-reference-data-warning>
        <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
        ${`${lists} could not be loaded.`} Some names on this page may be
        missing.
        <sl-button
          variant="text"
          size="small"
          ?loading=${this.retryingReferenceLists}
          @click=${() => this.retryReferenceLists()}
          style="margin-left: var(--sl-spacing-2x-small);"
          >Try again</sl-button
        >
      </sl-alert>
    `;
  }

  /** Readonly details do not need governance editor catalogs until opened. */
  private renderGovernanceDisclosure() {
    return html`<details
      class="flow-governance-disclosure"
      @toggle=${(event: Event) => {
        if ((event.target as HTMLDetailsElement).open)
          this.governanceOpened = true;
      }}
    >
      <summary>Governance</summary>
      ${this.governanceOpened ? this.renderGovernanceCard() : ''}
    </details>`;
  }

  /**
   * Per-flow governance override. Allowed MCP Tools scope what the agent
   * sees; this card governs how those calls (and model calls) are decided.
   */
  renderGovernanceCard() {
    if (!this.flowId) return '';
    return html`<flow-governance-card
        .flowId=${this.flowId}
        .allowedToolNames=${(this.flow.allowed_mcp_tools || []).map(
          (tool) => tool.tool_name
        )}
        ?inheritsFromAgent=${this.flowRunsAsAgent()}
      ></flow-governance-card>
      ${this.canEditFlows ? html`<flow-review-grant .flowId=${this.flowId}></flow-review-grant>` : nothing}`;
  }

  /** Employee flows run as a managed agent, whose settings fill gaps. */
  private flowRunsAsAgent(): boolean {
    const trigger = (this.flow as any).trigger_config;
    const agentConfig = (this.flow as any).agent_config;
    return Boolean(trigger?.employee_events && agentConfig?.target_agent_id);
  }

  renderFlowDetails() {
    return html`
      <!-- The dialog behind Run now: the prompt needs trigger values before
           anything can start. It used to be labelled a test, which it never
           was: the run it starts is a real one. -->
      <sl-dialog
        label="Values for the trigger event"
        .open=${this.showTestRunModal}
        @sl-request-close=${this.cancelTestRun}
      >
        <p style="margin-bottom: 1rem; color: var(--sl-color-neutral-600);">
          This flow's prompt references trigger event data. Provide the values
          to run it with. The run is a real one and spends like any other.
        </p>

        ${Object.keys(this.testRunPlaceholders).map(
          (placeholder) => html`
            <sl-input
              label="${placeholder}"
              placeholder="Enter test value"
              .value=${this.testRunPlaceholders[placeholder]}
              @sl-input=${(e: any) =>
                this.updatePlaceholderValue(placeholder, e.target.value)}
              style="margin-bottom: 1rem;"
            ></sl-input>
          `
        )}

        <div slot="footer" style="display: flex; gap: 8px;">
          <sl-button variant="default" @click=${this.cancelTestRun}>
            Cancel
          </sl-button>
          <sl-button variant="primary" @click=${this.submitTestRun}>
            Run now
          </sl-button>
        </div>
      </sl-dialog>

      <sl-dialog
        label="Start conversation"
        .open=${this.showConversationStart}
        @sl-request-close=${() => {
          this.showConversationStart = false;
        }}
      >
        <sl-textarea
          label="First message (optional)"
          help-text="Added to the flow’s initial prompt. Leave blank to use the prompt as saved."
          .value=${this.conversationFirstMessage}
          @sl-input=${(event: Event) => {
            this.conversationFirstMessage = (
              event.target as HTMLTextAreaElement
            ).value;
          }}
        ></sl-textarea>
        <sl-button
          slot="footer"
          variant="primary"
          ?loading=${this.startingConversation}
          @click=${() => void this.startConversation()}
          >Start conversation</sl-button
        >
      </sl-dialog>
      <view-header headerText="${this.flow.name}" width="wide">
        <div slot="top" style="margin-bottom: var(--sl-spacing-small);">
          <sl-button
            variant="text"
            size="small"
            href="/console/flows"
            style="margin-left: -12px;"
          >
            <sl-icon slot="prefix" name="arrow-left"></sl-icon> Back to flows
          </sl-button>
        </div>
        <div
          slot="main-column"
          style="display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: var(--sl-spacing-small); flex: 1; min-width: 0;"
        >
          <capability-extension
            name="resource-access"
            style="display: contents;"
            .context=${{ kind: 'flow', resourceId: this.flowId ?? '' }}
          ></capability-extension>
          ${
            (
              this.flow.agent_config?.interactive as
                { enabled?: boolean } | undefined
            )?.enabled
              ? html`<sl-button
                  variant="primary"
                  @click=${() => {
                    this.showConversationStart = true;
                  }}
                  >Start conversation</sl-button
                >`
              : nothing
          }
          <resource-actions
            .actions=${this.getFlowActions()}
          ></resource-actions>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${this.renderReferenceDataWarning()} ${this.renderConfigWarnings()}
          ${this.renderSummaryStrip()}
          ${(this.flow.agent_config?.interactive as { enabled?: boolean } | undefined)?.enabled ? html`<flow-conversation-list .flowId=${this.flowId || ''}></flow-conversation-list>` : nothing}
          ${
            this.flow?.agent_config?.native_result === true &&
            (!this.flow.result_schema || this.flow.validate_result === false)
              ? html`<sl-alert variant="danger" open data-native-result-error>
                  Native results require a result schema with validation
                  enabled. Edit this flow to enable schema validation or disable
                  native results.
                </sl-alert>`
              : nothing
          }
          ${this.renderFailingSince()}
          <!-- Only flows that run the ci_health_report collector have a CI
               health ledger; for every other flow the card stays hidden. -->
          <flow-ci-health-card
            .flowId=${this.flowId || ''}
          ></flow-ci-health-card>
          <!-- Recent executions come before the prompt (#1692): the runs are
               why the page is opened, the prompt is reference. -->
          <sl-card data-recent-executions>
            <div slot="header">
              <sl-icon name="clock-history"></sl-icon>
              Recent executions
            </div>
            ${
              this.recentExecutions.length === 0
                ? html`<p>
                    No executions yet.
                    ${
                      !this.flow.is_enabled
                        ? 'Choose Resume before starting a run.'
                        : this.isCiOnlyReview
                          ? 'Runs start from this flow’s CI identity.'
                          : 'Run now starts one.'
                    }
                  </p>`
                : html`
                    <div class="table-scroll">
                      <table class="styled-table executions-table">
                        <thead>
                          <tr>
                            <th>Subject</th>
                            <th class="col-status">Status</th>
                            <th class="col-started">Started</th>
                            <th class="col-duration">Duration</th>
                          </tr>
                        </thead>
                        <tbody>
                          ${this.recentExecutions.map(
                            (exec) => html`
                              <!-- The Started cell is the anchor to the run and
                                 the whole row is a convenience on top of it,
                                 as on the executions list, so the keyboard
                                 and cmd-click keep a route the View column
                                 used to provide. -->
                              <tr
                                class="execution-row"
                                @click=${(event: MouseEvent) =>
                                  this.openExecution(event, exec.id)}
                              >
                                <!-- Every row on this page is the same flow, so
                                   the subject is the only column that says
                                   which run is which; it keeps its link to
                                   the pull request or issue it came from. -->
                                <td class="subject-cell">
                                  ${renderExecutionSubject(exec)}
                                  ${renderPrecheckSkipLine(exec)}
                                </td>
                                ${
                                  this.liveConversation(exec)
                                    ? html`<td>
                                        <sl-badge
                                          class="chip"
                                          pill
                                          variant="neutral"
                                          data-testid="conversation-chip"
                                          >${`Conversation · ${conversationLabel(this.liveConversation(exec)!)}`}</sl-badge
                                        >
                                      </td>`
                                    : html`<td>
                                        <sl-badge
                                          class="chip ${
                                            this.getStatusVariant(
                                              exec.status
                                            ) === 'danger'
                                              ? 'solid'
                                              : ''
                                          }"
                                          pill
                                          variant=${this.getStatusVariant(exec.status)}
                                        >
                                          ${executionStatusLabel(exec.status)}
                                        </sl-badge>
                                      </td>`
                                }
                                <!-- Relative, absolute in the title, as every
                                   other list in the console states a time. -->
                                <td
                                  title=${formatLocalDateTime(exec.start_time)}
                                >
                                  <a
                                    class="row-link"
                                    href=${`/console/flows/executions/${exec.id}`}
                                    >${formatRelativeTime(exec.start_time)}</a
                                  >
                                </td>
                                <td>
                                  ${
                                    this.liveConversation(exec)
                                      ? html`<a
                                          href=${`/console/flow-conversations/${this.liveConversation(exec)!.id}/talk`}
                                          >Open Talk</a
                                        >`
                                      : executionDurationText(exec) || 'n/a'
                                  }
                                </td>
                              </tr>
                            `
                          )}
                        </tbody>
                      </table>
                    </div>
                    ${this.renderAllExecutionsLink()}
                  `
            }
          </sl-card>

          ${
            this.flow.recent_commit_trigger_skips?.length
              ? html`<sl-card>
                  <div slot="header">Skipped triggers</div>
                  <ul>
                    ${this.flow.recent_commit_trigger_skips.map(
                      (skip) => html`
                        <li title=${formatLocalDateTime(skip.timestamp)}>
                          A run already exists for commit
                          <code>${skip.commit_sha.slice(0, 8)}</code>.
                          <a
                            href=${`/console/flows/executions/${encodeURIComponent(skip.existing_execution_id)}`}
                            >Open existing run</a
                          >
                        </li>
                      `
                    )}
                  </ul>
                </sl-card>`
              : nothing
          }

          <!-- #1692: the definition follows the runs. -->
          <!-- Flow Info Card -->
          <sl-card data-flow-details>
            <div slot="header">
              <sl-icon name="info-circle"></sl-icon>
              Flow details
            </div>
            <div class="detail-grid">
              <span class="detail-label">Name</span>
              <span>${this.flow.name}</span>

              ${
                this.flow.description
                  ? html`
                      <span class="detail-label">Description</span>
                      <span>${this.flow.description}</span>
                    `
                  : ''
              }

              <span class="detail-label">Agent type</span>
              <span
                ><sl-badge class="chip" pill variant="neutral"
                  >${flowRuntimeLabel(this.flow.agent_type)}</sl-badge
                ></span
              >

              ${
                this.flow.ai_model_id
                  ? html`
                      <span class="detail-label">AI model</span>
                      <span>${this.getModelName(this.flow.ai_model_id)}</span>
                    `
                  : ''
              }

              <span class="detail-label">Trigger</span>
              <span title=${this.getTriggerSummary().title}
                >${this.getTriggerSummary().label}</span
              >

              ${
                this.flow.trigger_organization_id
                  ? html`
                      <span class="detail-label">Organization</span>
                      <span
                        >${this.getOrganizationName(
                          this.flow.trigger_organization_id
                        )}</span
                      >
                    `
                  : ''
              }
              ${
                this.flow.trigger_project_ids?.length
                  ? html`
                      <span class="detail-label">Projects</span>
                      <span
                        >${this.flow.trigger_project_ids
                          .map((id) => this.getProjectName(id))
                          .join(', ')}</span
                      >
                    `
                  : ''
              }
              ${this.renderRunLimits()}

              <span class="detail-label">Status</span>
              <span
                ><sl-badge
                  class="chip"
                  pill
                  variant=${this.flow.is_enabled ? 'success' : 'neutral'}
                  >${this.flow.is_enabled ? 'Enabled' : 'Paused'}</sl-badge
                ></span
              >

              ${
                this.flow.git_clone_config?.enabled
                  ? html`
                      <span class="detail-label">Git clone</span>
                      <span>Enabled</span>
                      <span class="detail-label">Flow source branch</span>
                      <span
                        >${
                          this.flow.git_clone_config.source_branch ||
                          'From trigger or repository default'
                        }</span
                      >
                    `
                  : ''
              }
              ${
                this.flow.custom_commands?.enabled && this.isAdmin
                  ? html`
                      <span class="detail-label">Custom commands</span>
                      <span
                        ><sl-badge class="chip" pill variant="warning"
                          >Enabled</sl-badge
                        ></span
                      >
                    `
                  : ''
              }
            </div>
          </sl-card>

          ${
            this.flow.prompt_template
              ? html`
                  <sl-card>
                    <div slot="header">
                      <sl-icon name="chat-left-text"></sl-icon>
                      Prompt Template
                    </div>
                    <pre
                      class="prompt-template ${this.promptExpanded ? '' : 'collapsed'}"
                      data-prompt-template
                    >
${this.flow.prompt_template}</pre>
                    ${
                      this.flow.prompt_template.split('\n').length > 10 ||
                      this.flow.prompt_template.length > 1200
                        ? html`<sl-button
                            class="prompt-toggle"
                            size="small"
                            variant="text"
                            data-prompt-toggle
                            aria-expanded=${this.promptExpanded ? 'true' : 'false'}
                            @click=${() => {
                              this.promptExpanded = !this.promptExpanded;
                            }}
                            >${
                              this.promptExpanded
                                ? 'Show less'
                                : 'Show full prompt'
                            }</sl-button
                          >`
                        : ''
                    }
                  </sl-card>
                `
              : ''
          }
          ${
            typeof this.flow.review_instructions === 'string' &&
            this.flow.review_instructions.trim()
              ? html`
                  <sl-card data-review-instructions>
                    <div slot="header">
                      <sl-icon name="shield-check"></sl-icon>
                      Review instructions
                    </div>
                    <pre
                      style="white-space: pre-wrap; word-wrap: break-word; font-family: var(--sl-font-mono); font-size: var(--sl-font-size-small); background: var(--sl-color-neutral-50); padding: var(--sl-spacing-medium); border-radius: var(--sl-border-radius-medium); margin: 0; max-height: 300px; overflow-y: auto;"
                    >
${this.flow.review_instructions}</pre>
                  </sl-card>
                `
              : ''
          }
          ${this.renderScheduleCard()}
          ${
            this.flow.trigger_event_source === 'webhook'
              ? html`<sl-card>
                  <div slot="header">Webhook</div>
                  ${this.renderWebhookSecretControls()}
                </sl-card>`
              : nothing
          }
          ${this.renderPublicationPolicy()} ${this.renderPlatformReviewCard()}
          ${this.renderGovernanceDisclosure()}
          ${
            this.flow.git_clone_config?.enabled &&
            (this.flow.git_clone_config.repositories?.length || 0) > 0
              ? html`
                  <sl-card>
                    <div slot="header">
                      <sl-icon name="git"></sl-icon>
                      Git Clone Configuration
                    </div>
                    ${(this.flow.git_clone_config.repositories || []).map(
                      (repo, index) => html`
                        <div
                          style="border-bottom: ${
                            index <
                            (this.flow.git_clone_config?.repositories?.length ||
                              0) -
                              1
                              ? '1px solid var(--sl-color-neutral-200)'
                              : 'none'
                          }; padding-bottom: ${
                            index <
                            (this.flow.git_clone_config?.repositories?.length ||
                              0) -
                              1
                              ? '12px'
                              : '0'
                          }; margin-bottom: ${
                            index <
                            (this.flow.git_clone_config?.repositories?.length ||
                              0) -
                              1
                              ? '12px'
                              : '0'
                          };"
                        >
                          <strong style="display: block; margin-bottom: 8px;">
                            Repository ${index + 1}
                          </strong>
                          <div
                            style="display: grid; grid-template-columns: 150px 1fr; gap: var(--sl-spacing-small); padding-left: var(--sl-spacing-medium);"
                          >
                            <strong>Tracker:</strong>
                            <span
                              >${
                                this.trackers.find(
                                  (t) => t.id === repo.tracker_id
                                )?.name || repo.tracker_id
                              }</span
                            >

                            <strong>Repository:</strong>
                            <span
                              >${
                                repo.repository_url ||
                                (repo.project_id
                                  ? this.getProjectName(repo.project_id)
                                  : 'Auto-detect from trigger')
                              }</span
                            >

                            <strong>Clone Path:</strong>
                            <span>${repo.clone_path}</span>

                            ${
                              repo.branch
                                ? html`
                                    <strong>Branch:</strong>
                                    <span>${repo.branch}</span>
                                  `
                                : ''
                            }
                          </div>
                        </div>
                      `
                    )}
                  </sl-card>
                `
              : ''
          }
          ${
            this.flow.custom_commands?.enabled && this.isAdmin
              ? html`
                  <sl-card>
                    <div slot="header">
                      <sl-icon name="terminal"></sl-icon>
                      Custom Commands
                      <sl-badge
                        variant="warning"
                        size="small"
                        style="margin-left: 8px;"
                        >Admin Only</sl-badge
                      >
                    </div>
                    <div>
                      <strong style="display: block; margin-bottom: 8px;"
                        >Commands:</strong
                      >
                      <pre
                        style="background: var(--sl-color-neutral-50); padding: 12px; border-radius: 4px; overflow-x: auto;"
                      >
${(this.flow.custom_commands.commands || []).join('\n')}</pre>
                    </div>
                  </sl-card>
                `
              : ''
          }
        </div>
      </div>
    `;
  }

  /**
   * A row opens its run, the way the executions list does.
   *
   * Modified clicks and clicks that landed on something with its own
   * destination (the subject's link to the pull request) are left alone.
   */
  private openExecution(event: MouseEvent, executionId: string): void {
    if (event.defaultPrevented) return;
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.button !== 0
    ) {
      return;
    }
    for (const node of event.composedPath()) {
      if (!(node instanceof HTMLElement)) continue;
      if (node.tagName === 'TR') break;
      const tag = node.tagName.toLowerCase();
      if (tag === 'a' || tag === 'sl-button' || tag === 'sl-icon-button') {
        return;
      }
    }
    Router.go(`/console/flows/executions/${executionId}`);
  }

  /**
   * The way out of the ten most recent runs.
   *
   * The card shows ten and used to stop there, with no hint that the flow has
   * 95 executions behind it and no route to them but the sidebar. The count
   * comes from the flow's own stats, so the link only claims a number the
   * server stated; without it the link still exists, unnumbered. The query
   * key is `flow_id`, which is what the executions view parses and what the
   * Flows list already links with.
   */
  /**
   * What this flow has done, before the runs that show it (F-02): runs and
   * spend over its lifetime, from the stats the flow read already carries,
   * and how the most recent finished runs went (failure rate, average
   * duration, last success), from the runs this page already loaded. The
   * sample is named in the title, never passed off as the lifetime.
   */
  private renderSummaryStrip() {
    const stats = this.flow?.execution_stats;
    if (!stats) return nothing;
    const total = Number(stats.total_execs || 0);
    const running = Number(stats.running_execs || 0);
    const cost = Number(stats.estimated_cost || 0);
    const finished = this.recentExecutions.filter((exec: any) =>
      ['SUCCEEDED', 'FAILED', 'STOPPED', 'CANCELLED', 'TIMEOUT'].includes(
        String(exec.status || '').toUpperCase()
      )
    );
    const failed = finished.filter((exec: any) =>
      ['FAILED', 'TIMEOUT'].includes(String(exec.status || '').toUpperCase())
    ).length;
    // Only runs that recorded both ends have a duration: parseUTCDate reads
    // a missing end as now, which would turn a legacy row into days.
    const durations = finished
      .filter((exec: any) => exec.start_time && exec.end_time)
      .map(
        (exec: any) =>
          parseUTCDate(exec.end_time).getTime() -
          parseUTCDate(exec.start_time).getTime()
      )
      .filter((ms: number) => Number.isFinite(ms) && ms > 0);
    const average = durations.length
      ? durations.reduce((sum: number, ms: number) => sum + ms, 0) /
        durations.length
      : null;
    const lastSuccess = finished.find(
      (exec: any) => String(exec.status || '').toUpperCase() === 'SUCCEEDED'
    );
    const sep = html`<span class="strip-sep" aria-hidden="true">·</span>`;
    return html`
      <div class="flow-summary-strip" data-testid="flow-summary-strip">
        <span title=${`${formatCountExact(total)} runs`}
          >${formatCount(total)} run${total === 1 ? '' : 's'}</span
        >
        ${running > 0 ? html`${sep}<span>${running} running</span>` : nothing}
        ${
          stats.held_since
            ? html`${sep}<span
                  data-testid="flow-summary-held"
                  title=${formatLocalDateTime(stats.held_since)}
                  >${governorHeldLine({
                    governor: stats.hold || {
                      held_by: stats.held_by || null,
                    },
                    since: stats.held_since,
                  })}</span
                >`
            : nothing
        }
        ${sep}<span title=${formatUsdExact(cost)}>${formatUsd(cost)} est.</span>
        ${
          finished.length
            ? html`${sep}<span
                  class="strip-sample"
                  data-testid="flow-summary-sample"
                  title=${`From the last ${finished.length} finished runs`}
                  >${Math.round((failed / finished.length) * 100)}%
                  failed${
                    average !== null
                      ? html` · avg ${flowDurationText(average)}`
                      : nothing
                  }${
                    lastSuccess
                      ? html` · last success
                        ${formatRelativeTime(lastSuccess.start_time)}`
                      : html` · no recent success`
                  }</span
                >`
            : nothing
        }
      </div>
    `;
  }

  private renderAllExecutionsLink() {
    const total = Number(this.flow?.execution_stats?.total_execs || 0);
    if (total > 0 && total <= this.recentExecutions.length) return '';
    const label =
      total > 0
        ? `View all ${formatCount(total)} executions`
        : 'View all executions';
    return html`
      <div class="all-executions">
        <a
          href=${`/console/flows/executions?flow_id=${encodeURIComponent(
            this.flowId || ''
          )}`}
          title=${total > 0 ? `${formatCountExact(total)} executions` : nothing}
          >${label}</a
        >
      </div>
    `;
  }

  /**
   * One-line trigger summary, the same reading the Flows list prints.
   *
   * This used to print the raw event ids ("pull_request_opened,
   * pull_request_updated") where the list said "Pull request opened, Pull
   * request updated" for the same flow.
   */
  getTriggerSummary(): { label: string; title: string } {
    const trackerNames: Record<string, string> = {};
    for (const tracker of this.trackers || []) {
      if (tracker?.id) trackerNames[tracker.id] = tracker.name || tracker.id;
    }
    return flowTriggerSummary(this.flow as Flow, trackerNames);
  }

  /** Fetch the next few run times for a schedule-triggered flow. */
  private async loadScheduleNextRuns() {
    if (
      this.flow?.trigger_event_source !== 'schedule' ||
      !this.flow.schedule_config
    ) {
      this.scheduleNextRuns = [];
      return;
    }
    try {
      const preview = await previewFlowSchedule(this.flow.schedule_config);
      this.scheduleNextRuns = preview.next_run_times.slice(0, 3);
    } catch (error) {
      console.error('Failed to preview flow schedule:', error);
      this.scheduleNextRuns = [];
    }
  }

  /**
   * Schedule summary card for schedule-triggered flows: human-readable
   * cadence, paused state (paused flow = schedule suspended), the next
   * runs, and the status of the most recent run.
   */
  renderScheduleCard() {
    if (
      this.flow.trigger_event_source !== 'schedule' ||
      !this.flow.schedule_config
    ) {
      return '';
    }
    const schedule = this.flow.schedule_state;
    const paused = !this.flow.is_enabled;
    const lastRun = this.recentExecutions[0];
    return html`
      <sl-card>
        <div slot="header">
          <sl-icon name="clock"></sl-icon>
          Schedule
        </div>
        <div
          style="display: grid; grid-template-columns: 150px 1fr; gap: var(--sl-spacing-medium);"
        >
          <strong>Runs:</strong>
          <span>${schedule?.description || 'Schedule'}</span>

          <strong>Status:</strong>
          <span>
            ${
              paused
                ? html`
                    <sl-badge variant="warning">Paused</sl-badge>
                    <span
                      style="color: var(--sl-color-neutral-600); margin-left: var(--sl-spacing-x-small);"
                    >
                      Schedule suspended — enable the flow to resume runs.
                    </span>
                  `
                : html`<sl-badge variant="success">Active</sl-badge>`
            }
          </span>

          ${
            !paused
              ? html`
                  <strong>Next runs:</strong>
                  <span>
                    ${
                      this.scheduleNextRuns.length > 0
                        ? html`
                            <ol
                              style="margin: 0; padding-left: 1.25rem; display: flex; flex-direction: column; gap: var(--sl-spacing-2x-small);"
                            >
                              ${this.scheduleNextRuns.map(
                                (t) => html`<li>${formatLocalDateTime(t)}</li>`
                              )}
                            </ol>
                          `
                        : 'No upcoming runs'
                    }
                  </span>
                `
              : ''
          }
          ${
            lastRun
              ? html`
                  <strong>Last run:</strong>
                  <span>
                    <sl-badge
                      class="chip"
                      pill
                      variant=${this.getStatusVariant(lastRun.status)}
                    >
                      ${executionStatusLabel(lastRun.status)}
                    </sl-badge>
                    <span
                      style="color: var(--sl-color-neutral-600); margin-left: var(--sl-spacing-x-small);"
                    >
                      ${formatLocalDateTime(lastRun.start_time)}
                    </span>
                  </span>
                `
              : ''
          }
        </div>
      </sl-card>
    `;
  }

  private async loadExecutionConversations(generation: number): Promise<void> {
    const interactive = this.flow?.agent_config?.interactive as
      { enabled?: boolean } | undefined;
    if (!interactive?.enabled || !this.flowId) return;
    try {
      const page = await conversationRequest<FlowConversation[]>(
        `flow-conversations?${new URLSearchParams({ flow_id: this.flowId })}`
      );
      if (generation !== this.flowLoadGeneration) return;
      this.conversationsByExecution = new Map(
        page
          .filter((thread) => thread.execution_id)
          .map((thread) => [thread.execution_id as string, thread])
      );
    } catch (error) {
      // The row falls back to the execution's own status.
      console.error('Failed to load flow conversations:', error);
    }
  }

  /**
   * The conversation a row hosts while both are live. A terminal execution
   * status from the socket wins over a conversation snapshot taken earlier,
   * so a finished run never keeps a stale "Conversation · Working" chip.
   */
  private liveConversation(exec: {
    id: string;
    status?: string;
  }): FlowConversation | null {
    const thread = this.conversationsByExecution.get(exec.id);
    if (!thread || thread.state === 'ended' || thread.state === 'failed')
      return null;
    if (
      TERMINAL_EXECUTION_STATUSES.has(String(exec.status || '').toUpperCase())
    )
      return null;
    return thread;
  }

  /** The executions pages' taxonomy, so a run reads the same everywhere. */
  getStatusVariant(status: string) {
    return executionStatusVariant(status);
  }

  private extractTriggerEventPlaceholders(): string[] {
    if (!this.flow.prompt_template) return [];

    // Extract all {{trigger_event.*}} placeholders
    const regex = /\{\{(trigger_event\.[^}]+)\}\}/g;
    const matches = [];
    let match;

    while ((match = regex.exec(this.flow.prompt_template)) !== null) {
      matches.push(match[1]); // Get the placeholder without the {{ }}
    }

    // Return unique placeholders
    return [...new Set(matches)];
  }

  private async startConversation(): Promise<void> {
    if (this.startingConversation || !this.flowId) return;
    this.startingConversation = true;
    if (
      !this.conversationStartRequest ||
      this.conversationStartRequest.flowId !== this.flowId ||
      this.conversationStartRequest.message !== this.conversationFirstMessage
    ) {
      this.conversationStartRequest = {
        flowId: this.flowId,
        request_id: crypto.randomUUID(),
        message: this.conversationFirstMessage,
      };
    }
    const { flowId, request_id, message } = this.conversationStartRequest;
    const options = { conversationId: request_id };
    const agent = {
      id: options.conversationId,
      display_name: this.flow?.name || 'Flow conversation',
    };
    try {
      await conversationRequest<FlowConversation>(
        `flows/${flowId}/conversations`,
        { request_id, message }
      );
      this.conversationStartRequest = null;
      this.showConversationStart = false;
      void this.loadExecutionConversations(this.flowLoadGeneration);
      openTalkWindow(agent, null, options);
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Could not start the conversation.',
        'danger'
      );
    } finally {
      this.startingConversation = false;
    }
  }

  async testRun() {
    if (!this.flowId) return;

    // Check if prompt template has trigger_event placeholders
    const placeholders = this.extractTriggerEventPlaceholders();

    if (placeholders.length > 0) {
      // Initialize placeholder values with empty strings
      this.testRunPlaceholders = {};
      placeholders.forEach((placeholder) => {
        this.testRunPlaceholders[placeholder] = '';
      });
      // Show modal to collect placeholder values
      this.showTestRunModal = true;
    } else {
      // No placeholders, trigger immediately
      await this.executeTestRun();
    }
  }

  async toggleFlowEnabled() {
    if (!this.flowId) return;

    try {
      // Toggle the enabled state
      const newEnabledState = !this.flow.is_enabled;

      // Update the flow on the backend; use the response so computed
      // fields (e.g. schedule_state for scheduled flows) stay fresh.
      const updated = await updateFlow(this.flowId, {
        is_enabled: newEnabledState,
      });

      // Update local state
      this.flow = {
        ...this.flow,
        ...(updated && typeof updated === 'object' ? updated : {}),
        is_enabled: newEnabledState,
      };

      // The switch already moved. Say so where the operator can see it.
      showToast(
        newEnabledState
          ? 'Flow enabled successfully'
          : 'Flow disabled successfully',
        'success'
      );
    } catch (error) {
      console.error('Failed to toggle flow enabled state:', error);
      const detail =
        error instanceof Error && error.message
          ? error.message
          : 'Failed to update flow. Please try again.';
      showToast(detail, 'danger');
    }
  }

  private async executeTestRun(triggerEventData?: Record<string, any>) {
    if (!this.flowId) return;
    try {
      const execution = await import('../../api').then((m) =>
        m.triggerFlowExecution(this.flowId!, triggerEventData)
      );
      // Navigate to execution view
      window.location.href = `/console/flows/executions/${execution.id}`;
    } catch (error) {
      console.error('Failed to trigger flow execution:', error);
      // The server says why (a read-only review flow names its CI route).
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not start the run. Try again.',
        'danger'
      );
    }
  }

  private async submitTestRun() {
    // Build nested object from placeholder keys
    const triggerEventData: Record<string, any> = {};

    Object.entries(this.testRunPlaceholders).forEach(([key, value]) => {
      // key is like "trigger_event.payload.object_attributes.url"
      // Remove "trigger_event." prefix
      const path = key.replace('trigger_event.', '').split('.');

      // Build nested object
      let current = triggerEventData;
      for (let i = 0; i < path.length; i++) {
        const segment = path[i];
        if (i === path.length - 1) {
          // Last segment, set the value
          current[segment] = value;
        } else {
          // Create nested object if it doesn't exist
          if (!current[segment]) {
            current[segment] = {};
          }
          current = current[segment];
        }
      }
    });

    // Close modal
    this.showTestRunModal = false;

    // Execute test run with custom data
    await this.executeTestRun(triggerEventData);
  }

  private cancelTestRun() {
    this.showTestRunModal = false;
    this.testRunPlaceholders = {};
  }

  private updatePlaceholderValue(placeholder: string, value: string) {
    this.testRunPlaceholders = {
      ...this.testRunPlaceholders,
      [placeholder]: value,
    };
  }

  private get webhookUrl(): string {
    return `${window.location.origin}${REST_API_PREFIX}/webhooks/flows/${this.flowId}/${this.newWebhookSecret || '{webhook_secret}'}`;
  }

  private renderWebhookSecretControls() {
    return html`
      <p>
        ${this.flow.webhook_secret_set ? 'Secret configured' : 'No secret configured'}
        ${this.flow.webhook_secret_hint ? html`(ending in ${this.flow.webhook_secret_hint})` : nothing}.
        Last rotated:
        ${
          this.flow.webhook_secret_rotated_at
            ? formatLocalDateTime(this.flow.webhook_secret_rotated_at)
            : 'Not recorded'
        }.
      </p>
      ${this.renderWebhookSignatureStatus()}
      ${
        this.canEditFlows
          ? html`
              <sl-input
                readonly
                label="Webhook URL"
                .value=${this.webhookUrl}
              ></sl-input>
              <p>
                ${
                  this.newWebhookSecret
                    ? 'This URL is shown once. Copy it now and update your webhook sender.'
                    : 'Use your saved secret in this URL. Rotate to get a new secret; existing integrations keep working until then.'
                }
              </p>
              ${this.newWebhookSecret ? html`<sl-button @click=${() => this.copyWebhookUrl()}>Copy URL</sl-button>` : nothing}
              <sl-button
                data-rotate-webhook-secret
                ?loading=${this.rotatingWebhookSecret}
                ?disabled=${this.rotatingWebhookSecret}
                @click=${() => this.rotateWebhookSecret()}
              >
                Rotate webhook secret
              </sl-button>
            `
          : nothing
      }
    `;
  }

  /** Read-only signature and input mapping status (#1415). */
  private renderWebhookSignatureStatus() {
    const config = this.flow.webhook_config || {};
    const inputCount = Object.keys(config.inputs || {}).length;
    return html`
      <p data-webhook-signature-status>
        ${
          this.flow.signing_secret_set
            ? html`Signed deliveries required (header
                <code>${config.signature_header || 'X-Preloop-Signature'}</code
                >, <code>${config.signature_scheme || 'timestamp'}</code>,
                <code>${config.signature_algorithm || 'sha256'}</code>).`
            : 'Deliveries are not signature-checked.'
        }
        ${inputCount ? html`Inputs: ${inputCount} mapped.` : nothing}
      </p>
    `;
  }

  private async rotateWebhookSecret(): Promise<void> {
    if (!this.flowId || !this.canEditFlows || this.rotatingWebhookSecret)
      return;
    const flowId = this.flowId;
    const generation = this.flowLoadGeneration;
    this.rotatingWebhookSecret = true;
    try {
      const confirmed = await confirmDialog({
        title: 'Rotate webhook secret',
        message: 'Replace this flow’s webhook secret?',
        detail:
          'The current URL stops working immediately. Copy the new URL and update every webhook sender.',
        confirmLabel: 'Rotate secret',
        variant: 'danger',
      });
      if (
        !confirmed ||
        this.flowId !== flowId ||
        generation !== this.flowLoadGeneration
      )
        return;
      const response = await rotateFlowWebhookSecret(flowId);
      if (
        !this.isConnected ||
        this.flowId !== flowId ||
        generation !== this.flowLoadGeneration
      ) {
        showToast(
          'Webhook secret rotated, but the new URL could not be displayed because the flow view changed. Rotate again from the flow page and update your webhook sender.',
          'warning',
          {
            label: 'Open flow',
            onClick: () =>
              Router.go(`/console/flows/${encodeURIComponent(flowId)}`),
          }
        );
        return;
      }
      this.newWebhookSecret = response.webhook_secret;
      this.flow = {
        ...this.flow,
        webhook_secret_set: response.webhook_secret_set,
        webhook_secret_hint: response.webhook_secret_hint,
        webhook_secret_rotated_at: response.webhook_secret_rotated_at,
        // Rotation is a configuration change: keep the revision current so
        // the next save from this page is not refused as stale.
        ...(typeof response.revision === 'number'
          ? { revision: response.revision }
          : {}),
      };
    } catch (error) {
      showToast(
        error instanceof Error
          ? error.message
          : 'Failed to rotate webhook secret',
        'danger'
      );
    } finally {
      this.rotatingWebhookSecret = false;
    }
  }

  async copyWebhookUrl(): Promise<void> {
    if (!this.newWebhookSecret) return;
    try {
      await navigator.clipboard.writeText(this.webhookUrl);
      showToast('Webhook URL copied', 'success');
    } catch {
      showToast(
        'Could not copy the URL. Select it and copy it manually.',
        'danger'
      );
    }
  }

  /**
   * Get AI models selectable for the selected agent type.
   *
   * The backend adapts gateway-backed models to the protocol each agent speaks
   * (OpenAI-, Anthropic-, or Gemini-compatible), so the form should not hide
   * models based on provider names.
   */
  getSelectableModels() {
    return this.models;
  }

  private getAgentProtocolLabel(agentType: string): string {
    switch (agentType) {
      case 'gemini':
        return 'Gemini-compatible gateway endpoint';
      case 'codex':
      case 'opencode':
      case 'aider':
      case 'openhands':
      default:
        return 'OpenAI-compatible gateway endpoint';
    }
  }

  async onBeforeLeave(_location: RouterLocation, commands: RouterCommands) {
    const form =
      this.shadowRoot?.querySelector<PreloopFlowForm>('preloop-flow-form');
    if (form && !(await form.confirmLeave())) return commands.prevent();
  }

  renderForm() {
    return repeat(
      this.flowReady ? [this._formInstanceId] : [],
      (instanceId) => instanceId,
      () => html`
        <preloop-flow-form
          .flow=${this.flow}
          .prefetchedAgents=${this.agentsLoaded ? this.longRunningAgents : null}
          @flow-submit=${(e: CustomEvent) => {
            // Hand the save back so the form's button stays busy until the
            // request settles; a double click must not create two flows.
            const save = this.saveFlowFromForm(e);
            e.detail.waitUntil?.(save);
          }}
          @flow-reload=${() =>
            this.loadFlowData(new URLSearchParams(window.location.search))}
          @flow-cancel=${() =>
            Router.go(
              this.isNew ? '/console/flows' : `/console/flows/${this.flowId}`
            )}
        ></preloop-flow-form>
      `
    );
  }

  private async saveFlowFromForm(e: CustomEvent): Promise<void> {
    const payload = e.detail.flow;
    // Read the form now: once dispatch ends, a target inside this view's
    // shadow root is cleared, so a later server error had nowhere to go.
    const form = e.target as {
      formError?: string;
      revisionConflict?: boolean;
      markSaved?: () => void;
    } | null;
    try {
      if (this.isNew) {
        if (this.sourcePresetId) {
          payload.source_preset_id = this.sourcePresetId;
          payload.prompt_customized = false;
          payload.tools_customized = false;
          payload.preset_update_available = false;
        }
        const newFlow = await createFlow(payload);
        if (e.detail.markSaved) e.detail.markSaved();
        Router.go(`/console/flows/${newFlow.id}`);
      } else {
        // Send the revision the form was loaded with, so a change someone
        // else saved meanwhile is reported instead of overwritten.
        await updateFlow(this.flowId!, payload, {
          revision: this.flow?.revision,
        });
        if (e.detail.markSaved) e.detail.markSaved();
        Router.go(`/console/flows/${this.flowId}`);
      }
    } catch (error: any) {
      if (form) {
        form.revisionConflict = error instanceof FlowRevisionConflictError;
        form.formError =
          error?.message || 'Failed to save flow. Please try again.';
      }
    }
  }

  handleInputChange(field: keyof Flow, e: Event) {
    const target = e.target as HTMLInputElement | HTMLTextAreaElement;
    let value: string | number | null = target.value;
    if (target.type === 'number') {
      value = value === '' ? null : Number(value);
    }
    this.flow = { ...this.flow, [field]: value };
  }

  async handleSubmit(e: Event) {
    e.preventDefault();
    this.formError = null;

    // Build payload with required fields
    const payload: any = {
      name: this.flow.name,
      chat_alias: this.flow.chat_alias || null,
      prompt_template: this.flow.prompt_template || '',
      agent_type: this.flow.agent_type || 'codex',
      agent_config:
        this.longRunningAgents.length > 0
          ? {
              execution_path: this.flowExecutionPath,
              target_agent_id:
                this.flowExecutionPath === 'persistent'
                  ? this.targetAgentId
                  : undefined,
            }
          : this.flow.agent_config || {},
      allowed_mcp_servers: this.flow.allowed_mcp_servers || [],
      allowed_mcp_tools: this.flow.allowed_mcp_tools || [],
    };

    // Add optional fields if they have values
    const optionalFields: (keyof Flow)[] = [
      'description',
      'icon',
      'trigger_event_source',
      'trigger_event_types',
      'trigger_organization_id',
      'trigger_project_ids',
      'trigger_config',
      'webhook_config',
      'schedule_config',
      'ai_model_id',
      'agent_type',
      'git_clone_config',
      'notifications',
      'custom_commands',
      'max_iterations',
      'max_budget',
      'is_preset',
      'is_enabled',
    ];

    for (const field of optionalFields) {
      const value = this.flow[field];
      if (value !== null && value !== undefined && value !== '') {
        payload[field] = value;
      }
    }

    try {
      if (this.isNew) {
        // If creating from a preset, include template tracking fields
        if (this.sourcePresetId) {
          payload.source_preset_id = this.sourcePresetId;
          // Mark as not customized initially - backend will compute hashes
          payload.prompt_customized = false;
          payload.tools_customized = false;
          payload.preset_update_available = false;
        }
        const newFlow = await createFlow(payload);
        Router.go(`/console/flows/${newFlow.id}`);
      } else {
        await updateFlow(this.flowId!, payload, {
          revision: this.flow?.revision,
        });
        // Redirect to flow view after successful update
        Router.go(`/console/flows/${this.flowId}`);
      }
    } catch (error: any) {
      // Extract error message - API functions now throw with actual error messages
      this.formError =
        error?.message || 'Failed to save flow. Please try again.';
      // Scroll to bottom where the error and submit button are
      window.scrollTo({ top: document.body.scrollHeight, behavior: 'smooth' });
    }
  }
  startPollingOrganizations(trackerId: string) {
    // Stop any existing polling
    if (this.organizationPollingInterval) {
      clearInterval(this.organizationPollingInterval);
    }

    this.isPollingOrganizations = true;
    this.organizationPollingInterval = window.setInterval(async () => {
      const allOrganizations = await listOrganizations();
      const orgs = allOrganizations.filter(
        (org: any) => org.tracker_id === trackerId
      );

      if (orgs.length > 0) {
        this.organizations = orgs;
        this.isPollingOrganizations = false;
        if (this.organizationPollingInterval) {
          clearInterval(this.organizationPollingInterval);
          this.organizationPollingInterval = undefined;
        }
        this.requestUpdate();
      }
    }, 2000);
  }

  startPollingProjects(orgId: string) {
    // Stop any existing polling
    if (this.projectPollingInterval) {
      clearInterval(this.projectPollingInterval);
    }

    this.isPollingProjects = true;
    this.projectPollingInterval = window.setInterval(async () => {
      const allProjects = await listProjects();
      const orgProjects = allProjects.filter(
        (proj: any) => proj.organization_id === orgId
      );

      if (orgProjects.length > 0) {
        // Store all projects for git clone project selection
        this.projects = allProjects;
        this.isPollingProjects = false;
        if (this.projectPollingInterval) {
          clearInterval(this.projectPollingInterval);
          this.projectPollingInterval = undefined;
        }
        this.requestUpdate();
      }
    }, 2000);
  }

  async handleTrackerChange(e: any) {
    const trackerId = e.target.value;

    // Handle special options
    if (trackerId === 'add_new') {
      // Navigate to trackers page - user can then click "Add tracker"
      window.location.href = '/console/trackers';
      return;
    }

    // Normal tracker selected
    this.flow.trigger_event_source = trackerId;
    this.flow.trigger_event_types = undefined; // Reset event types when tracker changes
    this.flow.trigger_organization_id = undefined;
    this.flow.trigger_project_ids = undefined;

    const allOrganizations = await listOrganizations();
    this.organizations = allOrganizations.filter(
      (org: any) => org.tracker_id === trackerId
    );

    // Start polling if no organizations yet
    if (this.organizations.length === 0) {
      this.startPollingOrganizations(trackerId);
    }

    this.requestUpdate();
  }

  async handleOrganizationChange(e: any) {
    const orgId = e.target.value;
    this.flow.trigger_organization_id = orgId;
    this.flow.trigger_project_ids = undefined;

    // Load all projects (needed for git clone project selection)
    const allProjects = await listProjects();
    this.projects = allProjects;

    // Start polling if no projects for this org yet
    const orgProjects = allProjects.filter(
      (proj: any) => proj.organization_id === orgId
    );
    if (orgProjects.length === 0) {
      this.startPollingProjects(orgId);
    }
  }

  @state()
  private customEventType = '';

  @state()
  private filtersExpanded = false;

  getEventOptions() {
    const tracker = this.trackers.find(
      (t) => t.id === this.flow.trigger_event_source
    );
    if (!tracker) return [];
    return getTrackerEventOptions(tracker.tracker_type);
  }

  handleEventChange(e: any) {
    const values = Array.from(e.target.value || []) as string[];
    this.flow.trigger_event_types = values.length > 0 ? values : undefined;
    if (!values.includes('other')) {
      this.customEventType = '';
    }
    this.requestUpdate();
  }

  getDefaultSelectedTools(): { server_name: string; tool_name: string }[] {
    return [];
  }

  renderToolSelection() {
    if (this._loadingReferenceData || this.availableTools.length === 0) {
      return html`
        <div
          style="display: flex; align-items: center; gap: var(--sl-spacing-small); padding: var(--sl-spacing-medium); color: var(--console-meta-color);"
        >
          <sl-spinner style="font-size: 1rem;"></sl-spinner>
          Loading tools…
        </div>
      `;
    }

    // Group tools by source
    const builtinTools = this.availableTools.filter(
      (tool) => tool.source === 'builtin'
    );
    const supportedBuiltinTools = builtinTools.filter(
      (tool) => tool.is_supported !== false
    );
    const mcpTools = this.availableTools.filter(
      (tool) => tool.source === 'mcp'
    );

    return html`
      <div>
        ${
          builtinTools.length > 0
            ? html`
                <div style="margin-bottom: 1.5rem;">
                  <h4
                    style="margin-bottom: 0.75rem; font-size: var(--console-text-body); color: var(--sl-color-neutral-700); font-weight: 600;"
                  >
                    Built-in tools
                  </h4>
                  <div
                    style="display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 0.75rem;"
                  >
                    ${supportedBuiltinTools.map(
                      (tool) => html`
                        <sl-checkbox
                          .checked=${this.isToolSelected(
                            'preloop-mcp',
                            tool.name
                          )}
                          @sl-change=${(e: any) =>
                            this.handleToolToggle(
                              'preloop-mcp',
                              tool.name,
                              e.target.checked
                            )}
                          ?disabled=${
                            !tool.is_enabled || tool.is_supported === false
                          }
                        >
                          ${tool.name}
                          ${
                            !tool.is_enabled
                              ? html`<sl-badge variant="neutral" size="small"
                                  >Disabled</sl-badge
                                >`
                              : ''
                          }
                        </sl-checkbox>
                      `
                    )}
                  </div>
                </div>
              `
            : ''
        }
        ${
          mcpTools.length > 0
            ? html`
                <div>
                  <h4
                    style="margin-bottom: 0.75rem; font-size: var(--console-text-body); color: var(--sl-color-neutral-700); font-weight: 600;"
                  >
                    MCP server tools
                  </h4>
                  <div
                    style="display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 0.75rem;"
                  >
                    ${mcpTools.map(
                      (tool) => html`
                        <sl-checkbox
                          .checked=${this.isToolSelected(
                            'preloop-mcp',
                            tool.name
                          )}
                          @sl-change=${(e: any) =>
                            this.handleToolToggle(
                              'preloop-mcp',
                              tool.name,
                              e.target.checked
                            )}
                          ?disabled=${
                            !tool.is_enabled || tool.is_supported === false
                          }
                        >
                          ${tool.name}
                          <sl-badge class="chip" variant="neutral" pill
                            >${tool.source_name}</sl-badge
                          >
                          ${
                            tool.is_supported === false
                              ? html`<sl-badge variant="warning" size="small"
                                  >Unsupported</sl-badge
                                >`
                              : ''
                          }
                          ${
                            !tool.is_enabled
                              ? html`<sl-badge variant="neutral" size="small"
                                  >Disabled</sl-badge
                                >`
                              : ''
                          }
                        </sl-checkbox>
                      `
                    )}
                  </div>
                </div>
              `
            : ''
        }
      </div>
    `;
  }

  isToolSelected(serverName: string, toolName: string): boolean {
    if (!this.flow.allowed_mcp_tools) return false;
    return this.flow.allowed_mcp_tools.some(
      (tool) => tool.server_name === serverName && tool.tool_name === toolName
    );
  }

  handleToolToggle(serverName: string, toolName: string, checked: boolean) {
    if (!this.flow.allowed_mcp_tools) {
      this.flow.allowed_mcp_tools = [];
    }

    if (checked) {
      // Add tool
      this.flow.allowed_mcp_tools.push({
        server_name: serverName,
        tool_name: toolName,
      });
    } else {
      // Remove tool
      this.flow.allowed_mcp_tools = this.flow.allowed_mcp_tools.filter(
        (tool) =>
          !(tool.server_name === serverName && tool.tool_name === toolName)
      );
    }

    this.requestUpdate();
  }

  getModelName(modelId: string): string {
    const model = this.models.find((m: any) => m.id === modelId);
    return model?.name || modelId;
  }

  getTrackerName(trackerId: string | undefined): string {
    if (!trackerId) return 'Unknown';
    const tracker = this.trackers.find((t: any) => t.id === trackerId);
    return tracker?.name || trackerId;
  }

  getOrganizationName(orgId: string | undefined): string {
    if (!orgId) return 'Unknown';
    const org = this.organizations.find((o: any) => o.id === orgId);
    return org?.name || orgId;
  }

  getProjectName(projectId: string | undefined): string {
    if (!projectId) return 'Unknown';
    const project = this.projects.find((p: any) => p.id === projectId);
    return project?.name || projectId;
  }

  handleTriggerTypeChange(newType: 'webhook' | 'tracker') {
    this.triggerType = newType;

    if (newType === 'webhook') {
      // Set webhook trigger
      this.flow.trigger_event_source = 'webhook';
      this.flow.trigger_event_types = ['webhook'];
      // Clear tracker-specific fields
      this.flow.trigger_organization_id = undefined;
      this.flow.trigger_project_ids = undefined;
    } else {
      // Clear webhook fields
      this.flow.trigger_event_source = undefined;
      this.flow.trigger_event_types = undefined;
    }

    this.requestUpdate();
  }

  renderWebhookTriggerFields() {
    if (!this.isNew) {
      return html`
        <div>
          <p
            style="margin-bottom: var(--sl-spacing-medium); color: var(--sl-color-neutral-600);"
          >
            This flow will be triggered when a POST request is sent to the
            webhook URL below.
          </p>
          ${this.renderWebhookSecretControls()}
          <div>
            <label
              style="display: block; margin-bottom: 0.5rem; font-weight: 500;"
            >
              Example Payload
            </label>
            <sl-textarea
              aria-label="Resolved prompt preview"
              readonly
              rows="6"
              value='{
  "data": "your custom data",
  "event": "custom_event",
  "any_key": "any_value"
}'
              style="font-family: monospace;"
            ></sl-textarea>
            <p
              style="margin-top: 0.5rem; color: var(--sl-color-neutral-600); font-size: 0.875rem;"
            >
              The payload will be available in your prompt template via
              <code>{{trigger_event.payload.*}}</code>
            </p>
          </div>
        </div>
      `;
    }

    // For new flows, show info message
    return html`
      <div>
        <p style="color: var(--sl-color-neutral-600); margin: 0;">
          <sl-icon name="info-circle"></sl-icon>
          After saving, rotate the webhook secret to get a URL shown once. You
          can then use it to trigger this flow from external services.
        </p>
      </div>
    `;
  }

  private openAddTrackerDialog(): void {
    Router.go('/console/trackers');
  }

  renderTrackerTriggerFields() {
    // If no trackers, show add tracker button
    if (this.trackers.length === 0) {
      return html`
        <div style="text-align: center; padding: var(--sl-spacing-2x-large);">
          <p
            style="margin-bottom: var(--sl-spacing-medium); color: var(--sl-color-neutral-600);"
          >
            You don't have any trackers configured yet.
          </p>
          <sl-button variant="primary" @click=${this.openAddTrackerDialog}>
            <sl-icon slot="prefix" name="plus-lg"></sl-icon>
            Add tracker
          </sl-button>
        </div>
      `;
    }

    return html`
      <div class="form-grid">
        <sl-select
          label="Tracker"
          .value=${this.flow.trigger_event_source || ''}
          @sl-change=${this.handleTrackerChange}
        >
          ${this.trackers.map(
            (tracker) =>
              html`<sl-option value=${tracker.id}>${tracker.name}</sl-option>`
          )}
        </sl-select>
        <sl-select
          label="Organization"
          .value=${this.flow.trigger_organization_id || ''}
          @sl-change=${this.handleOrganizationChange}
          ?disabled=${
            this.isPollingOrganizations || !this.flow.trigger_event_source
          }
        >
          ${
            this.isPollingOrganizations
              ? html`<sl-option value="">
                  <sl-spinner style="font-size: 1rem;"></sl-spinner>
                  Loading organizations…
                </sl-option>`
              : this.organizations.length === 0 &&
                  this.flow.trigger_organization_id
                ? html`<sl-option value=${this.flow.trigger_organization_id}>
                    ${this.flow.trigger_organization_id} (syncing...)
                  </sl-option>`
                : this.organizations.map(
                    (org) =>
                      html`<sl-option value=${org.id}>${org.name}</sl-option>`
                  )
          }
        </sl-select>
        <sl-select
          label="Projects"
          multiple
          clearable
          .value=${this.flow.trigger_project_ids || []}
          @sl-change=${(e: any) => {
            const values = Array.from(e.target.value || []) as string[];
            this.flow.trigger_project_ids =
              values.length > 0 ? values : undefined;
            this.requestUpdate();
          }}
          ?disabled=${
            this.isPollingProjects || !this.flow.trigger_organization_id
          }
          help-text="Select one or more projects, or leave empty for all projects in the organization"
        >
          ${
            this.isPollingProjects
              ? html`<sl-option value="">
                  <sl-spinner style="font-size: 1rem;"></sl-spinner>
                  Loading projects…
                </sl-option>`
              : (() => {
                  // Filter projects by selected organization for trigger
                  const orgProjects = this.projects.filter(
                    (proj: any) =>
                      proj.organization_id === this.flow.trigger_organization_id
                  );
                  return orgProjects.map(
                    (proj: any) =>
                      html`<sl-option value=${proj.id}>${proj.name}</sl-option>`
                  );
                })()
          }
        </sl-select>
        <sl-select
          label="Events"
          multiple
          .value=${this.flow.trigger_event_types || []}
          @sl-change=${(e: any) => {
            const values = Array.from(e.target.value || []) as string[];
            this.flow.trigger_event_types =
              values.length > 0 ? values : undefined;
            this.requestUpdate();
          }}
          help-text="Select one or more events to trigger this flow"
        >
          ${this.getEventOptions().map(
            (event) =>
              html`<sl-option value=${event.value}>${event.name}</sl-option>`
          )}
          <sl-option value="other">Other</sl-option>
        </sl-select>
        ${
          this.flow.trigger_event_types?.includes('other')
            ? html`
                <sl-input
                  label="Custom Event"
                  .value=${this.customEventType}
                  @sl-input=${(e: any) => (this.customEventType = e.target.value)}
                ></sl-input>
              `
            : ''
        }
      </div>

      ${this.flow.trigger_event_source ? this.renderEventFilters() : ''}
    `;
  }

  renderEventFilters() {
    if (!this.flow.trigger_config) {
      this.flow.trigger_config = {};
    }

    const tracker = this.trackers.find(
      (t) => t.id === this.flow.trigger_event_source
    );
    if (!tracker) return '';

    // Check if any filters are defined
    const hasFilters =
      this.flow.trigger_config &&
      Object.keys(this.flow.trigger_config).length > 0;

    // Show filters if expanded or if any filter is already defined
    const showFilters = this.filtersExpanded || hasFilters;

    // Determine if this is a PR/MR event
    const eventTypes = this.flow.trigger_event_types || [];
    const isMREvent = eventTypes.some(
      (et) => et?.includes('merge_request') || et?.includes('pull_request')
    );

    return html`
      <div style="margin-top: 1.5rem;">
        <div
          style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.75rem;"
        >
          <label style="font-weight: 500;">
            Event Filters (Optional)
            <span style="font-weight: 400; color: var(--sl-color-neutral-600);">
              - Only trigger when conditions match
            </span>
          </label>
          ${
            !showFilters
              ? html`
                  <sl-button
                    size="small"
                    @click=${() => (this.filtersExpanded = true)}
                  >
                    <sl-icon slot="prefix" name="plus-circle"></sl-icon>
                    Add Filters
                  </sl-button>
                `
              : html`
                  <sl-button
                    size="small"
                    variant="text"
                    @click=${() => (this.filtersExpanded = false)}
                  >
                    <sl-icon slot="prefix" name="dash-circle"></sl-icon>
                    Hide Filters
                  </sl-button>
                `
          }
        </div>

        ${
          showFilters
            ? html`
                <div class="form-grid">
                  <!-- Author/Creator filter -->
                  <sl-input
                    label="Created By (username)"
                    placeholder="e.g., octocat, admin@example.com"
                    .value=${this.flow.trigger_config?.author || ''}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.author = value;
                      } else {
                        delete this.flow.trigger_config.author;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by who created the issue/PR"
                  ></sl-input>

                  <!-- Assignee filter -->
                  <sl-input
                    label="Assigned To (username)"
                    placeholder="e.g., john_doe"
                    .value=${this.flow.trigger_config?.assignee || ''}
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.assignee = value;
                      } else {
                        delete this.flow.trigger_config.assignee;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by assignee (matches if any assignee matches)"
                  ></sl-input>

                  <!-- Reviewer filter (PR/MR only) -->
                  ${
                    isMREvent
                      ? html`
                          <sl-input
                            label="${
                              tracker.tracker_type === 'gitlab'
                                ? 'Reviewer (username)'
                                : 'Requested Reviewer (username)'
                            }"
                            placeholder="e.g., jane_smith"
                            .value=${this.flow.trigger_config?.reviewer || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.reviewer = value;
                              } else {
                                delete this.flow.trigger_config.reviewer;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Filter by reviewer (matches if any reviewer matches)"
                          ></sl-input>
                        `
                      : ''
                  }

                  <!-- Labels filter -->
                  <sl-input
                    label="Labels (comma-separated)"
                    placeholder="e.g., bug, critical, backend"
                    .value=${
                      (
                        this.flow.trigger_config?.labels as string[] | undefined
                      )?.join(', ') || ''
                    }
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.labels = value
                          .split(',')
                          .map((l: string) => l.trim())
                          .filter((l: string) => l.length > 0);
                      } else {
                        delete this.flow.trigger_config.labels;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Filter by labels (triggers if ANY label matches)"
                  ></sl-input>

                  <!-- All-of labels filter (route by tag, e.g. complexity) -->
                  <sl-input
                    label="Issue must also carry all of these labels"
                    placeholder="e.g. complexity:low"
                    .value=${
                      (
                        this.flow.trigger_config?.labels_all as
                          string[] | undefined
                      )?.join(', ') || ''
                    }
                    @sl-input=${(e: any) => {
                      if (!this.flow.trigger_config)
                        this.flow.trigger_config = {};
                      const value = e.target.value.trim();
                      if (value) {
                        this.flow.trigger_config.labels_all = value
                          .split(',')
                          .map((l: string) => l.trim())
                          .filter((l: string) => l.length > 0);
                      } else {
                        delete this.flow.trigger_config.labels_all;
                      }
                      this.requestUpdate();
                    }}
                    help-text="Comma-separated. Every label must be on the issue (checked after the change), in addition to the filter above"
                  ></sl-input>

                  <!-- Milestone filter (GitHub/GitLab only) -->
                  ${
                    trackerHasMilestones(tracker.tracker_type)
                      ? html`
                          <sl-input
                            label="Milestone"
                            placeholder="e.g., v1.0, Sprint 10"
                            .value=${this.flow.trigger_config?.milestone || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.milestone = value;
                              } else {
                                delete this.flow.trigger_config.milestone;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Filter by milestone name"
                          ></sl-input>
                        `
                      : ''
                  }

                  <!-- Priority filter (Jira, Azure Boards) -->
                  ${
                    trackerHasIssuePriority(tracker.tracker_type)
                      ? html`
                          <sl-select
                            label="Priority"
                            .value=${this.flow.trigger_config?.priority || ''}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value;
                              if (value) {
                                this.flow.trigger_config.priority = value;
                              } else {
                                delete this.flow.trigger_config.priority;
                              }
                              this.requestUpdate();
                            }}
                            clearable
                          >
                            <sl-option value="">Any Priority</sl-option>
                            <sl-option value="Highest">Highest</sl-option>
                            <sl-option value="High">High</sl-option>
                            <sl-option value="Medium">Medium</sl-option>
                            <sl-option value="Low">Low</sl-option>
                            <sl-option value="Lowest">Lowest</sl-option>
                          </sl-select>

                          <sl-input
                            label="Issue Type"
                            placeholder="e.g., Task, Bug, Story"
                            .value=${this.flow.trigger_config?.issue_type || ''}
                            @sl-input=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              const value = e.target.value.trim();
                              if (value) {
                                this.flow.trigger_config.issue_type = value;
                              } else {
                                delete this.flow.trigger_config.issue_type;
                              }
                              this.requestUpdate();
                            }}
                            help-text="Filter by Jira issue type"
                          ></sl-input>
                        `
                      : ''
                  }

                  <!-- Merge Request / Pull Request State Filters -->
                  ${
                    isMREvent && tracker.tracker_type !== 'jira'
                      ? html`
                          <sl-checkbox
                            ?checked=${this.flow.trigger_config?.merged === true}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              if (e.target.checked) {
                                this.flow.trigger_config.merged = true;
                              } else {
                                delete this.flow.trigger_config.merged;
                              }
                              this.requestUpdate();
                            }}
                          >
                            Only when
                            ${
                              tracker.tracker_type === 'gitlab'
                                ? 'Merge Request'
                                : 'Pull Request'
                            }
                            is merged
                          </sl-checkbox>

                          <sl-checkbox
                            ?checked=${this.flow.trigger_config?.draft === false}
                            @sl-change=${(e: any) => {
                              if (!this.flow.trigger_config)
                                this.flow.trigger_config = {};
                              if (e.target.checked) {
                                this.flow.trigger_config.draft = false;
                              } else {
                                delete this.flow.trigger_config.draft;
                              }
                              this.requestUpdate();
                            }}
                          >
                            Only when marked as ready (not draft)
                          </sl-checkbox>

                          ${
                            tracker.tracker_type === 'gitlab'
                              ? html`
                                  <sl-checkbox
                                    ?checked=${
                                      this.flow.trigger_config
                                        ?.detailed_merge_status === 'approved'
                                    }
                                    @sl-change=${(e: any) => {
                                      if (!this.flow.trigger_config)
                                        this.flow.trigger_config = {};
                                      if (e.target.checked) {
                                        this.flow.trigger_config.detailed_merge_status =
                                          'approved';
                                      } else {
                                        delete this.flow.trigger_config
                                          .detailed_merge_status;
                                      }
                                      this.requestUpdate();
                                    }}
                                  >
                                    Only when approved
                                  </sl-checkbox>

                                  <sl-select
                                    label="Merge Status"
                                    .value=${this.flow.trigger_config?.state || ''}
                                    @sl-change=${(e: any) => {
                                      if (!this.flow.trigger_config)
                                        this.flow.trigger_config = {};
                                      const value = e.target.value;
                                      if (value) {
                                        this.flow.trigger_config.state = value;
                                      } else {
                                        delete this.flow.trigger_config.state;
                                      }
                                      this.requestUpdate();
                                    }}
                                    clearable
                                    help-text="Filter by merge request state"
                                  >
                                    <sl-option value="">Any State</sl-option>
                                    <sl-option value="opened">Opened</sl-option>
                                    <sl-option value="closed">Closed</sl-option>
                                    <sl-option value="merged">Merged</sl-option>
                                  </sl-select>
                                `
                              : tracker.tracker_type === 'github'
                                ? html`
                                    <sl-select
                                      label="Pull Request State"
                                      .value=${this.flow.trigger_config?.state || ''}
                                      @sl-change=${(e: any) => {
                                        if (!this.flow.trigger_config)
                                          this.flow.trigger_config = {};
                                        const value = e.target.value;
                                        if (value) {
                                          this.flow.trigger_config.state =
                                            value;
                                        } else {
                                          delete this.flow.trigger_config.state;
                                        }
                                        this.requestUpdate();
                                      }}
                                      clearable
                                      help-text="Filter by pull request state"
                                    >
                                      <sl-option value="">Any State</sl-option>
                                      <sl-option value="open">Open</sl-option>
                                      <sl-option value="closed"
                                        >Closed</sl-option
                                      >
                                    </sl-select>

                                    <sl-select
                                      label="Mergeable State"
                                      .value=${
                                        this.flow.trigger_config
                                          ?.mergeable_state || ''
                                      }
                                      @sl-change=${(e: any) => {
                                        if (!this.flow.trigger_config)
                                          this.flow.trigger_config = {};
                                        const value = e.target.value;
                                        if (value) {
                                          this.flow.trigger_config.mergeable_state =
                                            value;
                                        } else {
                                          delete this.flow.trigger_config
                                            .mergeable_state;
                                        }
                                        this.requestUpdate();
                                      }}
                                      clearable
                                      help-text="Filter by whether PR can be merged"
                                    >
                                      <sl-option value="">Any</sl-option>
                                      <sl-option value="clean"
                                        >Clean (can merge)</sl-option
                                      >
                                      <sl-option value="unstable"
                                        >Unstable (tests failing)</sl-option
                                      >
                                      <sl-option value="dirty"
                                        >Dirty (merge conflict)</sl-option
                                      >
                                      <sl-option value="blocked"
                                        >Blocked</sl-option
                                      >
                                    </sl-select>
                                  `
                                : ''
                          }
                        `
                      : ''
                  }
                </div>

                <sl-alert variant="primary" open style="margin-top: 1rem;">
                  <sl-icon slot="icon" name="info-circle"></sl-icon>
                  <strong>How filters work:</strong> Leave empty to match all
                  events. When multiple filters are set, ALL conditions must
                  match for the flow to trigger.
                </sl-alert>
              `
            : ''
        }
      </div>
    `;
  }
}
