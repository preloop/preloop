import { pageCrumb, type CrumbLink } from '../../components/page-crumb';
import { pageFrameStyles } from '../../styles/page-frame';
import { ActivityRefresh } from '../../utils/activity-refresh';
import { onLiveReturn } from '../../utils/live-return';
import { readReviewCost, type ReviewCost } from '../../repair-api';
import { estimated } from '../../pull-request-cost';
import { flowDetailLayout, pendingCaseRows } from './flow-detail-route';
import { consoleHref } from '../../console-route-aliases';
import '../../components/review-setup';
import '../../components/flow-creation';
import type { FlowCreation } from '../../components/flow-creation';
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
  failureCategoryChipLabel,
  failureCategoryLabel,
  runCause,
  failureCategoryTooltip,
} from '../../utils/failure-category';
import { REST_API_PREFIX } from '../../api-path';
import { flowPrice } from './flow-price';
import { formatUsd, formatUsdExact } from '../../utils/money';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import { tableScrollStyles } from '../../styles/table-scroll';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type TemplateResult,
} from 'lit';
import { guard } from 'lit/directives/guard.js';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import { Router, type RouterCommands, type RouterLocation } from '../../router';
import type { PreloopFlowForm } from '../../components/preloop-flow-form';
import {
  currentUserProfile,
  hasConsoleIdentity,
  type UserProfile,
  getUserProfile,
  onApiCachesInvalidated,
  onUserProfileRead,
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
  getRunners,
  getFlowRepositoryProject,
  getAccountAgents,
  getAllFlowSummaries,
  previewFlowSchedule,
  getFlowExecutionsPage,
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
import { gitLabProjectSummary } from '../../utils/gitlab-project-filter';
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
import { matchesVerificationUpdate } from '../../components/flow-verification-profile';
import { statusBadge } from '../../utils/status-badge';
import { hasPermission } from '../../permissions';
import '../../components/preloop-flow-form';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '../../components/icon-selector.ts';
import '../../components/resource-actions.ts';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor, offersAction } from '../../actions';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import {
  getNavigation,
  isNewConsole,
  subscribeConsolePreferences,
} from '../../utils/console-preferences';
import consoleStyles from '../../styles/console-styles.css?inline';
import type { Flow } from '../../types';
import { consoleDialogStyles } from '../../styles/console-dialog';
import '../../components/capability-extension';
import '../../components/view-header';
import '../../components/flow-edit-review';
import '../../components/console-route-skeleton';
import {
  flowStepsStyles,
  renderFlowSteps,
} from '../../components/flow-edit-review';
import {
  flowEditChanges,
  sameSetting,
  previewFlowEdit,
  type FlowEditReview,
} from '../../flow-edit-api';
import {
  readStatus,
  sameScope,
  SectionRefused,
  type ConsoleReadCache,
  type ConsoleScope,
} from '../../console-read-cache';
import { pageTitle } from '../../utils/page-title';
import { readableError } from '../../utils/read-error';
import { backToFlows } from './flows-route';
import { RunWindow } from './run-window';
import { readCount, scrollerOf } from './grouped-list';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../../console-session';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import {
  CASE_FILTERS,
  CASES_PAGE_SIZE,
  FLOW_TABS,
  casesRangeText,
  caseLocation,
  casePlace,
  rememberCase,
  type CasePlace,
  flowHeaderSentence,
  flowLoadProblem,
  flowNeighbours,
  isUuid,
  flowState,
  flowStateVariant,
  flowTabFromSearch,
  flowTabHref,
  type CaseFilter,
  type FlowTab,
} from './flow-console-page';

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
  'organizations',
  'projects',
] as const;

type ReferenceList = (typeof REFERENCE_LISTS)[number];

const REFERENCE_LIST_LABELS: Record<ReferenceList, string> = {
  trackers: 'trackers',
  models: 'models',
  organizations: 'organizations',
  projects: 'projects',
};

const REFERENCE_LIST_FETCHERS: Record<
  ReferenceList,
  (flow: Flow) => Promise<any[]>
> = {
  trackers: () => getTrackers(),
  models: () => getAIModels(),
  organizations: () => listOrganizations(),
  projects: async (flow) => {
    const ids = new Set(flow.trigger_project_ids ?? []);
    for (const repo of flow.git_clone_config?.repositories ?? [])
      if (repo.project_id && !repo.repository_url) ids.add(repo.project_id);
    const organizationId = flow.trigger_organization_id;
    const projects =
      organizationId && flow.trigger_project_ids?.length
        ? await listProjects({ organizationId })
        : [];
    // A project can belong to another organization, or the flow may name none.
    const missing = [...ids].filter(
      (id) => !projects.some((project) => project.id === id)
    );
    const reads = await Promise.allSettled(
      missing.map(getFlowRepositoryProject)
    );
    let failure: Error | undefined;
    for (const read of reads) {
      if (read.status === 'fulfilled') projects.push(read.value);
      // Removed, or not this reader's: an answer, so nothing to try again.
      else if (![403, 404].includes(readStatus(read.reason) ?? 0))
        failure = read.reason;
    }
    // The names that did load stay on the page beside the warning.
    if (failure) throw Object.assign(failure, { loaded: projects });
    return projects;
  },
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

interface DetailAction {
  id: string;
  revision: Flow['revision'];
  grant: 'execute_flows' | 'delete_flows' | 'edit_flows';
  reader: UserProfile;
  scope?: string;
  costBeforeNavigation?: boolean;
  controller: AbortController;
  isCurrent: () => boolean;
}

/** Only unsent fields and their provenance can outlive a Run question. */
interface RunDraft {
  id: string;
  revision: number;
  prompt: string;
  source: Flow['trigger_event_source'];
  login: string;
  reader: UserProfile;
  scope: ConsoleScope;
  hadCost: boolean;
  navigation: ReturnType<typeof getNavigation>;
  values: Record<string, string>;
  focus: number;
  waiting?: symbol;
  successor?: ConsoleReadCache | null;
}

interface DraftCheck {
  previous: ConsoleReadCache;
  enabled: boolean;
  focused: boolean;
  generation: number;
  waiting: boolean;
  successor?: ConsoleReadCache | null;
}

interface ViewCheck {
  mode: 'view';
  reader: UserProfile;
  focused: boolean;
}

/** The mounted editor, as far as a refused save writes back to it. */
type EditorForm = HTMLElement & {
  formError?: string;
  revisionConflict?: boolean;
};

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
    // The page's tab is part of the address but not of what is read.
    const withoutTab = (search: string) => {
      const params = new URLSearchParams(search);
      params.delete('tab');
      return params.toString();
    };
    const changed =
      this.flowId !== nextFlowId ||
      withoutTab(this._routeSearch) !== withoutTab(nextSearch) ||
      this.isEditing !== nextIsEditing;

    if (
      changed ||
      (this._routeSearch !== nextSearch &&
        (this.checkingRun || this.showTestRunModal))
    )
      this.dismissAction();
    // The next flow does not wait out the rest of this one's slow read.
    if (this.flowId !== nextFlowId) this.runActivity.reset();
    this.flowId = nextFlowId;
    this._routeSearch = nextSearch;
    this.isEditing = nextIsEditing;

    if (this.initialized && changed) {
      if (this.checkingDraft) {
        this.discardFlow();
        this.requestUpdate();
        return;
      }
      void this.loadFlowData();
    } else {
      this.requestUpdate();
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
        :host([inert]) {
          visibility: hidden;
        }
        .open-flow {
          display: inline-flex;
          align-items: center;
          margin-inline-start: var(--sl-spacing-x-small);
        }
        @media (max-width: 767px), (pointer: coarse) {
          .open-flow {
            min-height: 44px;
          }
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
          /* On a phone the three fixed columns alone fill the card, which
           left the subject zero pixels. The floor keeps 160px for it; the
           table then scrolls inside .table-scroll, not the page. */
          min-width: 568px;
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

        /* ── New console flow page (per-person switch) ───────────────── */
        .case-subject {
          min-width: 0;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .case-link {
          color: var(--console-link-color);
          font-weight: 600;
          text-decoration: none;
        }
        .case-cost {
          display: block;
        }
        .case-cost .stroke {
          width: 5em;
        }
        .cases-foot {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
          align-items: center;
          justify-content: space-between;
          border-top: 1px solid var(--console-hairline);
          padding-block: var(--sl-spacing-small);
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          font-variant-numeric: tabular-nums;
        }
        .case-note {
          color: var(--console-help-color, var(--console-meta-color));
        }
        .flow-page .flow-governance-disclosure {
          min-width: 0;
        }
        .flow-page flow-governance-card,
        .flow-page flow-review-grant {
          display: block;
          max-width: 100%;
          overflow-x: auto;
          margin-bottom: var(--sl-spacing-medium);
        }
        .flow-page .flow-governance-disclosure summary {
          cursor: pointer;
          color: var(--console-link-color);
          padding-block: var(--sl-spacing-medium);
        }
        .flow-revision,
        .flow-card .meta {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          margin: 0;
        }
        .gitlab-projects {
          overflow-wrap: anywhere;
        }
        .tool-list {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small);
          list-style: none;
          margin: var(--sl-spacing-small) 0;
          padding: 0;
        }
        .edit-foot {
          display: flex;
          gap: var(--sl-spacing-small);
          justify-content: flex-end;
          margin-top: var(--sl-spacing-large);
        }
        .edit-step-title:focus {
          outline: none;
        }
      `,
      flowDetailLayout,
      flowStepsStyles,
    ],
    pageFrameStyles,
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
  @state() private canCreateFlows = false;
  @state() private canRunFlows = false;
  @state() private canDeleteFlows = false;
  private costScope?: ConsoleReadCache;
  private removeCostListener?: () => void;
  private stopProfile?: () => void;
  private stopReset?: () => void;
  private flowLogin = getConsoleReaderIdentity();
  private verificationRead?: {
    id?: string;
    cache?: ConsoleReadCache;
    reader: ReturnType<typeof currentUserProfile>;
    confirmed: boolean;
    viewCheck?: ViewCheck;
  };
  private verificationReceipt?: Pick<
    Flow,
    'revision' | 'git_clone_config' | 'effective_publication_policy'
  >;
  private costRevision = 0;
  private flowCostRevision: number | undefined = 0;

  private costPermitted(accountId?: string): boolean {
    const profile = currentUserProfile();
    const session = currentConsoleSession();
    return (
      !!profile?.account_id &&
      (!accountId || accountId === profile.account_id) &&
      this.flowLogin === getConsoleReaderIdentity() &&
      matchesConsoleReader(profile) &&
      hasPermission(profile.permissions, 'view_flows') &&
      hasPermission(profile.permissions, 'view_cost') &&
      (!session
        ? !this.costScope?.disposed
        : hasPermission(session.permissions, 'view_flows') &&
          hasPermission(session.permissions, 'view_cost'))
    );
  }

  private get canViewCost(): boolean {
    return (
      this.flowCostRevision === this.costRevision &&
      this.costPermitted(this.flow.account_id)
    );
  }

  /** A later grant cannot authorize a price read before access changed. */
  private withdrawCost = (): void => {
    this.costRevision++;
    this.requestUpdate();
  };

  /** Editors must drop the previous session's writable draft in either frame. */
  private get sessionBoundFlow(): boolean {
    return (
      this.consolePage ||
      (!isNewConsole() &&
        (this.isEditing ||
          this.isNew ||
          !!this.flow.git_clone_config?.verification))
    );
  }

  protected willUpdate(): void {
    if (!this.isConnected) return;
    const session = currentConsoleSession();
    const scope = session?.cache;
    const draft = this.checkingDraft;
    if (draft) {
      if (draft.waiting) return;
      this.checkingDraft = undefined;
      this.inert = false;
      if (draft.generation === this.flowLoadGeneration)
        this.reconcileDraft(draft);
    }
    if (scope && this.costScope !== scope) {
      // Disposal clears the Classic verification profile along with its draft.
      // The resulting access error still needs a read in the replacement scope.
      const replaced =
        this.costScope?.disposed &&
        (this.sessionBoundFlow || this.loadProblem === 'no-access');
      if (
        replaced &&
        hasPermission(session.permissions, 'view_flows') &&
        (!this.isEditing || hasPermission(session.permissions, 'edit_flows'))
      ) {
        this.permissionsKnown = false;
        this.readPermissions();
        void this.loadFlowData();
      }
      this.removeCostListener?.();
      this.costScope = scope;
      this.removeCostListener = scope.onDispose(() => {
        this.withdrawCost();
        // The new page reloads the definition. Classic can retain its
        // existing detail through a Cost-only profile refresh.
        const action = this.detailAction;
        const profile = currentUserProfile();
        if (this.consolePage && this.detailHeading()?.matches(':focus'))
          this.focusAfterRun = true;
        if (
          (session.enabled || this.consolePage) &&
          (action || this.checkingRun)
        )
          this.suspendRun(scope);
        else if (
          action &&
          (!profile ||
            !this.sameFlowReader(action.reader, profile) ||
            !this.sameDraftAccess(action.reader, profile) ||
            hasPermission(action.reader.permissions, 'view_cost') ===
              hasPermission(profile.permissions, 'view_cost'))
        )
          this.dismissAction(true);
        if (!this.sessionBoundFlow) return;
        const read = this.verificationRead;
        const viewCheck = scope.permissionCheck && read?.viewCheck;
        if (
          !this.inert &&
          this.isEditing &&
          (viewCheck ||
            (this.canEditFlows &&
              this.flowReady &&
              read?.confirmed &&
              this.editStep !== 3 &&
              !this.editSaving))
        ) {
          if (viewCheck) {
            // Navigation can replace the cache again after edit withdrawal.
            // Retire the read even if the previous link already rendered.
            ++this.flowLoadGeneration;
            this.editRead?.abort();
            this.flowReady = false;
          } else if (this.editStep === 2) {
            // Keep only an unfinished form, never a pending review or save.
            this.editRead?.abort();
            this.editReview = null;
            this.editBusy = false;
            this.editStep = 1;
          }
          const draft: DraftCheck = {
            previous: scope,
            enabled: session.enabled,
            focused:
              this.matches(':focus-within') ||
              (!!viewCheck?.focused &&
                document.activeElement === document.body),
            generation: this.flowLoadGeneration,
            waiting: !!scope.permissionCheck,
          };
          this.inert = true;
          this.checkingDraft = draft;
          void scope.permissionCheck?.then((successor) => {
            if (this.checkingDraft !== draft) return;
            draft.waiting = false;
            draft.successor = successor ?? null;
            this.requestUpdate();
          });
        } else this.discardFlow();
      });
    }
  }

  /** Retire the entire read, including work still waiting for its first reply. */
  private discardFlow(check?: ViewCheck): void {
    this.flowLoadGeneration++;
    this._formInstanceId++;
    this.verificationRead = undefined;
    this.verificationReceipt = undefined;
    this.casesRead?.abort();
    this.resetEdit();
    this.unsubscribe?.();
    this.editorFlows = undefined;
    this.cases = null;
    this.casesTotal = null;
    this.caseFocus = undefined;
    this.caseReturn = undefined;
    this.trackers = [];
    this.projects = [];
    this.organizations = [];
    this.models = [];
    this.longRunningAgents = [];
    this.agentsLoaded = false;
    this.targetAgentId = '';
    this.flowExecutionPath = 'ephemeral';
    this.sourcePresetId = undefined;
    this.scheduleNextRuns = [];
    this.showConversationStart = false;
    this.isAdmin = false;
    this.conversationsByExecution = new Map();
    this.recentExecutions = [];
    this.flow = { name: '', agent_type: 'codex' };
    this.newWebhookSecret = null;
    this.canEditFlows = false;
    this.canCreateFlows = false;
    this.canDeleteFlows = false;
    this.canRunFlows = false;
    this.permissionsKnown = true;
    if (check) {
      this.applyPermissions(check.reader);
      void this.loadFlowData(check);
      return;
    }
    this.showFlowDenied();
  }

  private showFlowDenied(): void {
    this.loadProblem = 'no-access';
    this.loadError = 'This flow is outside your access.';
    this.accessibilityStatus.announce(this.loadError);
    this.flowReady = true;
  }

  private checkingDraft?: DraftCheck;

  /** Only the same reader and record can follow a replacement cache. */
  private reconcileDraft(draft: DraftCheck): void {
    const next = currentConsoleSession();
    const profile = currentUserProfile();
    const read = this.verificationRead;
    const before = read?.reader;
    const scope = draft.previous.scope;
    if (
      next &&
      next.enabled === draft.enabled &&
      (draft.successor === undefined || next.cache === draft.successor) &&
      next.enabled === isNewConsole() &&
      sameScope(scope, {
        ...next.cache.scope,
        accessRevision: scope.accessRevision,
      }) &&
      read?.cache === draft.previous &&
      read.id === this.flowId &&
      (read.viewCheck
        ? read.viewCheck.reader === before
        : read.confirmed &&
          this.flow.id === read.id &&
          this.flow.account_id === scope.account) &&
      !!this.flowLogin &&
      this.flowLogin === getConsoleReaderIdentity() &&
      hasConsoleIdentity(profile) &&
      matchesConsoleReader(profile) &&
      before?.permissions &&
      profile.permissions &&
      this.sameFlowReader(before, profile) &&
      profile.permissions.includes('view_flows') &&
      next.permissions === profile.permissions
    ) {
      if (!profile.permissions.includes('edit_flows')) {
        this.discardFlow({
          mode: 'view',
          reader: profile,
          focused: draft.focused,
        });
        return;
      }
      if (
        !read.viewCheck &&
        this.sameDraftAccess(before, profile) &&
        (draft.successor ||
          before.permissions.includes('view_cost') !==
            profile.permissions.includes('view_cost'))
      ) {
        read.cache = next.cache;
        read.reader = profile;
        this.costScope = undefined;
        return;
      }
    }
    this.discardFlow();
  }

  @state() private editChanged = false;

  /** The caller's rights are read; until then the primary keeps its place. */
  @state() private permissionsKnown = false;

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

  /** The saved schedule has no run time at all. */
  @state()
  private scheduleNever = false;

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

  // New console only (the per-person switch): the tabbed flow page, its
  // paged Recent cases and the three-step Edit flow.
  @state() private loadProblem: 'no-access' | 'error' | null = null;
  @state() private casesFilter: CaseFilter = 'all';
  @state() private casesPage = 0;
  @state() private cases: any[] | null = null;
  @state() private casesTotal: number | null = null;
  @state() private casesFailed = false;
  // A case refusal wins over a definition read completing in the same load.
  private runsRefused = false;
  private casesRead?: AbortController;
  /** Live updates were away, so an older page can be out of date too. */
  private casesMissed = false;
  private readonly runActivity = new ActivityRefresh(() => {
    const generation = this.flowLoadGeneration;
    void this.runActivity.run(() =>
      Promise.all([
        this.consolePage && (this.casesPage === 0 || this.casesMissed)
          ? this.readCases(generation, true)
          : undefined,
        this.loadExecutionConversations(generation),
      ])
    );
  });
  private caseWindow = new RunWindow();
  private caseScroller?: HTMLElement;
  private caseFrame = 0;
  private caseResize?: ResizeObserver;
  private caseReturn?: CasePlace;
  private caseFocus?: string;
  private restoringCases = false;
  @state() private casesStale = false;
  @state() private editStep: 1 | 2 | 3 = 1;
  @state() private editReview: FlowEditReview | null = null;
  @state() private editBusy = false;
  @state() private editError = '';
  @state() private editStale = false;
  @state() private editSaving = false;
  @state() private savedRevision: number | null = null;
  private editOriginal?: Flow;
  private editDraft: Record<string, unknown> | null = null;
  private editMarkSaved?: () => void;
  private editRead?: AbortController;

  private unsubscribe?: () => void;

  disconnectedCallback() {
    this.rangeRead?.abort();
    this.rangeKey = '';
    this.rangeCost = undefined;
    super.disconnectedCallback();
    this.dismissAction();
    this.stopProfile?.();
    this.stopReset?.();
    this.costRevision++;
    this.removeCostListener?.();
    this.removeCostListener = undefined;
    this.caseScroller?.removeEventListener('scroll', this.measureCases);
    window.removeEventListener('scroll', this.measureCases);
    this.caseResize?.disconnect();
    cancelAnimationFrame(this.caseFrame);
    this.headingAnnounced = false;
    if (this.consolePage && document.title === this.flowDocumentTitle)
      document.title = pageTitle('Console');
    if (this.checkingDraft) {
      this.checkingDraft = undefined;
      this.inert = false;
    }
    // A reattached detail needs a fresh read before its actions can run.
    this.initialized = false;
    this.permissionsKnown = false;
    this.canEditFlows = this.canCreateFlows = false;
    this.canRunFlows = this.canDeleteFlows = false;
    if (this.isEditing || (this.isNew && !isNewConsole())) {
      this.flowReady = false;
      this.resetEdit();
      this.flow = { name: '', agent_type: 'codex' };
    }
    this.costScope = undefined;
    this.verificationRead = undefined;
    this.verificationReceipt = undefined;
    this.newWebhookSecret = null;
    ++this.flowLoadGeneration;
    this.casesRead?.abort();
    this.editRead?.abort();
    this.runActivity.reset();
    // Disconnect from WebSocket
    this.unsubscribe?.();
  }

  async connectedCallback() {
    super.connectedCallback();
    this.stopProfile = onUserProfileRead((profile) => {
      if (this.detailAction) {
        if (
          this.actionAllowed(this.detailAction, profile) &&
          (!this.consolePage ||
            !this.showTestRunModal ||
            this.sameDraftAccess(this.detailAction.reader, profile))
        )
          this.detailAction.reader = profile;
        else this.dismissAction(true);
      }
      this.reconcileFlowReader(profile);
      if (this.verificationRead) this.verificationRead.reader ??= profile;
      if (!this.costPermitted()) this.withdrawCost();
      else this.requestUpdate();
    });
    this.stopReset = onApiCachesInvalidated((reason) => {
      if (reason !== 'refresh') this.dismissAction();
      const read = this.verificationRead;
      if (read && !read.cache && !isNewConsole()) {
        // A cache clear alone can leave a same-login draft mounted. Retain
        // its reader for comparison, never as authority to submit.
        if (!this.flowLogin || this.flowLogin !== getConsoleReaderIdentity())
          this.discardFlow();
      } else if (reason !== 'refresh') this.verificationRead = undefined;
      if (reason !== 'refresh') this.verificationReceipt = undefined;
      this.withdrawCost();
    });

    if (this.consolePage) {
      this.caseResize = new ResizeObserver(this.measureCases);
      this.caseResize.observe(this);
      window.addEventListener('scroll', this.measureCases, { passive: true });
    }
    this.readPermissions();

    if (!this.initialized) {
      this.initialized = true;
      const urlParams = new URLSearchParams(window.location.search);
      this.isEditing = urlParams.get('edit') === 'true';
      this._routeSearch = window.location.search || '';
      await this.loadFlowData();
    }
  }

  private applyPermissions(profile: UserProfile): void {
    this.isAdmin = profile.is_superuser || false;
    const permissions =
      currentConsoleSession()?.permissions ?? profile.permissions;
    this.canRunFlows = hasPermission(permissions, 'execute_flows');
    this.canDeleteFlows = hasPermission(permissions, 'delete_flows');
    this.canEditFlows =
      hasPermission(permissions, 'view_flows') &&
      hasPermission(permissions, 'edit_flows') &&
      hasPermission(profile.permissions, 'view_flows') &&
      hasPermission(profile.permissions, 'edit_flows');
    this.canCreateFlows =
      hasPermission(permissions, 'create_flows') &&
      hasPermission(profile.permissions, 'create_flows');
  }

  private sameFlowReader(before: UserProfile, profile: UserProfile): boolean {
    return (
      before.id === profile.id &&
      before.account_id === profile.account_id &&
      (before.person_id ?? before.id) === (profile.person_id ?? profile.id) &&
      (!Array.isArray(before.permissions) || Array.isArray(profile.permissions))
    );
  }

  private sameDraftAccess(before: UserProfile, profile: UserProfile): boolean {
    const grants = (user: UserProfile) =>
      JSON.stringify(user.permissions?.filter((p) => p !== 'view_cost').sort());
    return (
      before.is_superuser === profile.is_superuser &&
      before.is_account_owner === profile.is_account_owner &&
      JSON.stringify(before.team_ids) === JSON.stringify(profile.team_ids) &&
      grants(before) === grants(profile)
    );
  }

  /** Recheck a retained read even when the frame keeps the same cache. */
  private reconcileFlowReader(profile: UserProfile): void {
    const read = this.verificationRead;
    const cache = currentConsoleSession()?.cache;
    if (
      !read?.reader ||
      this.checkingDraft ||
      (this.sessionBoundFlow && (read.cache?.disposed || read.cache !== cache))
    )
      return;
    const before = read.reader;
    if (
      !hasConsoleIdentity(profile) ||
      !matchesConsoleReader(profile) ||
      !this.flowLogin ||
      this.flowLogin !== getConsoleReaderIdentity() ||
      !this.sameFlowReader(before, profile)
    ) {
      this.discardFlow();
      return;
    }
    if (!this.isNew && !hasPermission(profile.permissions, 'view_flows')) {
      this.discardFlow();
      // Without a preferences cache Classic has no replacement scope to
      // trigger a reload. Keep only the denied reader and route for comparison.
      if (
        !cache &&
        !isNewConsole() &&
        this.isEditing &&
        read.id === this.flowId
      )
        this.verificationRead = {
          id: read.id,
          reader: profile,
          confirmed: false,
        };
      return;
    }
    const editing = this.isEditing || this.isNew;
    const sameAccess = this.sameDraftAccess(before, profile);
    const editDenied = this.permissionsKnown && !this.canEditFlows;
    this.applyPermissions(profile);
    const permitted = this.isNew ? this.canCreateFlows : this.canEditFlows;
    if (this.isEditing && !this.isNew && editDenied && permitted) {
      // Start over from the server. Never restore the withdrawn draft.
      void this.loadFlowData({ mode: 'edit', reader: profile });
      return;
    }
    if (editing && (!permitted || !sameAccess)) {
      if (
        !this.isNew &&
        !permitted &&
        !hasPermission(profile.permissions, 'edit_flows') &&
        hasPermission(currentConsoleSession()?.permissions, 'view_flows')
      ) {
        this.discardFlow({
          mode: 'view',
          reader: profile,
          focused: this.matches(':focus-within'),
        });
      } else {
        this.discardFlow();
      }
      return;
    }
    // A later grant must not revive controls from before its withdrawal.
    if (read.cache !== cache || !sameAccess)
      this.verificationRead = { ...read, reader: profile, cache };
    else read.reader = profile;
  }

  private readPermissions(): void {
    const scope = currentConsoleSession()?.cache;
    const active = () =>
      this.isConnected &&
      !scope?.disposed &&
      scope === currentConsoleSession()?.cache;
    void (async () => {
      try {
        const currentUser = await getUserProfile();
        if (!active() || currentUser !== currentUserProfile()) return;
        if (this.verificationRead) this.verificationRead.reader ??= currentUser;
        this.applyPermissions(currentUser);
      } catch (error) {
        if (!active()) return;
        console.error('Failed to get current user:', error);
        this.isAdmin = false;
      } finally {
        if (active()) this.permissionsKnown = true;
      }
    })();
  }

  private flowLoadGeneration = 0;

  // The callable picker and review grant need the same paged inventory.
  // Limit reuse to one editor mount, including reloads of the same flow.
  private editorFlows?: ReturnType<typeof getAllFlowSummaries>;
  private readonly loadEditorFlows = () =>
    (this.editorFlows ??= getAllFlowSummaries());

  /**
   * Hosted review setup (from #3209): only a new flow without an explicit
   * preset link, and only in the new console.
   */
  private get reviewSetup(): boolean {
    const params = new URLSearchParams(this._routeSearch);
    return (
      isNewConsole() &&
      !this.flowId &&
      params.get('setup') === 'reviews' &&
      !params.has('preset_id')
    );
  }

  /** The review sheet keeps its title and actions visible during entry. */
  get handlesConsoleEntry(): boolean {
    return this.reviewSetup;
  }

  private async loadFlowData(
    check?: ViewCheck | { mode: 'edit'; reader: UserProfile }
  ): Promise<void> {
    this.editorFlows = undefined;
    const generation = ++this.flowLoadGeneration;
    const cache = currentConsoleSession()?.cache;
    if (
      this.verificationRead?.id !== this.flowId ||
      this.verificationRead?.cache !== cache ||
      this.flowLogin !== getConsoleReaderIdentity()
    )
      this.verificationReceipt = undefined;
    this.verificationRead = undefined;
    this.runsRefused = false;
    this.newWebhookSecret = null;
    this.agentsLoaded = false;
    this.flowReady = false;
    this.loadError = null;
    this.referenceListsFailed = [];
    this.governanceOpened = false;
    this._formInstanceId += 1;

    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.projects = [];
    this.organizations = [];
    this.recentExecutions = [];
    if (this.reviewSetup || (isNewConsole() && !this.flowId)) {
      this.requestUpdate();
      return;
    }

    this.flowLogin = getConsoleReaderIdentity();
    this.verificationRead = {
      id: this.flowId,
      cache,
      reader: currentUserProfile(),
      confirmed: false,
      viewCheck: check?.mode === 'view' ? check : undefined,
    };
    if (this.flowId) {
      this.isNew = false;
      const costRevision =
        currentUserProfile() && !this.costPermitted()
          ? undefined
          : this.costRevision;
      let flow: Flow;
      this.loadProblem = null;
      this.resetEdit();
      // Listen before the first read. What changes while the flow or its lists
      // still load would otherwise reach nobody.
      if (!this.isEditing && check?.mode !== 'view')
        this.connectToFlowUpdates();
      // Cases need only the flow id: read them beside the flow, not after.
      if (this.consolePage && !this.isEditing) {
        const { filter, page } = caseLocation(this._routeSearch);
        this.casesFilter = filter;
        this.casesPage = page;
        this.caseReturn = casePlace(
          currentConsoleSession()?.cache,
          this.flowId,
          filter,
          page
        );
        this.caseWindow = this.caseReturn?.rows ?? new RunWindow();
        this.caseFocus = this.caseReturn?.id;
        this.restoringCases = false;
        this.cases = null;
        this.casesTotal = null;
        void this.loadCases(generation);
      }
      try {
        if (check) {
          // A saved or in-flight read may predate the withdrawal.
          this.editRead = new AbortController();
          flow = await getFlow(this.flowId, this.editRead.signal);
        } else {
          flow = await this.readFlow(this.flowId, generation, costRevision);
        }
      } catch (error) {
        if (generation !== this.flowLoadGeneration) return;
        this.stopFlowUpdates();
        this.loadProblem = flowLoadProblem(error);
        const noAccess = this.loadProblem === 'no-access';
        const fallback = readStatus(error)
          ? 'The server could not complete the request.'
          : 'The flow could not be loaded.';
        this.loadError = noAccess
          ? 'This flow is outside your access.'
          : readableError(error, fallback);
        if (this.consolePage) {
          this.casesRead?.abort();
          this.cases = null;
          if (noAccess) {
            currentConsoleSession()?.cache.invalidate(
              'flow',
              'flow-cases',
              'flow-cases.count',
              'flow.cost'
            );
            this.flow = { name: '', agent_type: 'codex' };
          }
          this.accessibilityStatus.announce(
            noAccess ? this.loadError : 'Could not read the flow.'
          );
        }
        this.flowReady = true;
        return;
      }
      if (generation !== this.flowLoadGeneration) return;
      if (
        check &&
        (this.verificationRead?.reader !== check.reader ||
          !this.canOpenFlow(flow))
      ) {
        this.showFlowDenied();
        return;
      }
      if (check?.mode === 'view' && this.verificationRead) {
        // Keep only the identity of the readable detail. Opening it reads it again.
        this.verificationRead.confirmed = true;
        this.flow = {
          ...this.flow,
          id: flow.id,
          account_id: flow.account_id,
          revision: flow.revision,
        };
        this.flowReady = true;
        await this.updateComplete;
        if (check.focused && generation === this.flowLoadGeneration) {
          check.focused = false;
          if (document.activeElement === document.body)
            this.renderRoot.querySelector<HTMLElement>('.open-flow')?.focus();
        }
        return;
      }
      if (
        this.isEditing &&
        (this.flowLogin !== getConsoleReaderIdentity() ||
          flow.id !== this.flowId ||
          (flow.account_id &&
            this.verificationRead?.reader &&
            flow.account_id !== this.verificationRead.reader.account_id))
      ) {
        this.discardFlow();
        return;
      }
      if (this.verificationRead) this.verificationRead.confirmed = true;
      this.flowCostRevision = costRevision;
      if (this.consolePage && this.isEditing) {
        // The form binds to a mutable object. Keep both the cache and the
        // comparison base independent of that working copy.
        this.editOriginal = flow;
        this.flow = structuredClone(flow);
      } else this.flow = flow;
      if (this.runsRefused || flow.execution_stats === null)
        this.withholdRunHistory();
      if (!this.isEditing) this.flowReady = true;

      this.triggerType =
        this.flow.trigger_event_source === 'webhook'
          ? 'webhook'
          : this.flow.trigger_event_source === 'schedule'
            ? 'schedule'
            : 'tracker';

      if (!this.isEditing) {
        void this.loadScheduleNextRuns();
        // Page one already contains the last ten runs. A filtered or deeper
        // link needs the same unfiltered sample as the classic summary.
        if (
          !this.runsRefused &&
          (!this.consolePage || this.casesPage || this.casesFilter !== 'all')
        )
          void getFlowExecutions({
            flowId: this.flowId,
            limit: 10,
            part: this.consolePage ? 'page' : undefined,
          })
            .then((executions) => {
              if (generation !== this.flowLoadGeneration || this.runsRefused)
                return;
              this.setRecentExecutions(executions);
            })
            .catch((error) => {
              if (generation !== this.flowLoadGeneration) return;
              if ([401, 403, 404].includes(readStatus(error) ?? 0))
                this.withholdRunHistory();
              else
                console.error('Failed to load recent flow executions:', error);
            });
        if (!this.runsRefused) void this.loadExecutionConversations(generation);

        void this.loadPinnedRunner(generation);
        this._loadingReferenceData = true;
        try {
          const failed = await this.loadReferenceLists(
            REFERENCE_LISTS.filter((list) => {
              if (list === 'models') return Boolean(flow.ai_model_id);
              if (list === 'organizations')
                return Boolean(flow.trigger_organization_id);
              if (list === 'projects')
                return Boolean(
                  flow.trigger_project_ids?.length ||
                  flow.git_clone_config?.repositories?.some(
                    (repo) => repo.project_id && !repo.repository_url
                  )
                );
              if (list === 'trackers')
                return (
                  this.triggerType === 'tracker' ||
                  Boolean(flow.git_clone_config?.repositories?.length)
                );
              return false;
            }),
            generation
          );
          if (generation !== this.flowLoadGeneration) return;
          this.referenceListsFailed = failed;
        } finally {
          this._loadingReferenceData = false;
        }
      }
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
  }

  /** The new console paints the flow page; the old one keeps its own. */
  private get consolePage(): boolean {
    return isNewConsole() && Boolean(this.flowId) && !this.reviewSetup;
  }

  /**
   * Read the flow. On the new console's flow page a saved read paints at
   * once and the refresh replaces it; the editor always waits for a fresh
   * read, so a draft never starts from an old revision.
   */
  private async readFlow(
    flowId: string,
    generation: number,
    costRevision: number | undefined
  ): Promise<Flow> {
    const cache = this.consolePage ? currentConsoleSession()?.cache : null;
    if (!cache) return this.currentConfiguration(await getFlow(flowId));
    const { hit, refresh } = cache.read<Flow>(
      { resource: 'flow', filters: { id: flowId } },
      async () => {
        const flow: Flow = await getFlow(flowId);
        // A pending cache refresh can outlive a renewal in the same scope.
        // Keep the metadata usable without saving the retired measurements.
        if (flow.execution_stats && costRevision !== this.costRevision) {
          flow.execution_stats = {
            ...flow.execution_stats,
            estimated_cost: null,
            cost: null,
            window_unpriced_requests: null,
            token_usage: null,
            unpriced_requests: null,
          };
        }
        return this.currentConfiguration(flow);
      }
    );
    if (hit && !this.isEditing && generation === this.flowLoadGeneration) {
      // A cache hit cannot reauthorize a price withdrawn on this mount.
      this.flow = this.currentConfiguration(hit.value);
      this.flowReady = true;
    }
    return refresh;
  }

  /** A case page, its count and the definition can finish in any order. */
  private withholdRunHistory(): void {
    this.runsRefused = true;
    this.stopFlowUpdates();
    this.casesRead?.abort();
    this.cases = this.casesTotal = null;
    this.caseFocus = this.caseReturn = undefined;
    this.recentExecutions = [];
    this.conversationsByExecution.clear();
    const withheld = { execution_stats: null, recent_commit_trigger_skips: [] };
    this.flow = { ...this.flow, ...withheld };
    const cache = currentConsoleSession()?.cache;
    cache?.invalidate('flow-cases', 'flow-cases.count', 'flow.cost');
    // Clear just this saved projection. Invalidating the definition would
    // also abort its independently permitted refresh on a return visit.
    if (!this.flowId) return;
    const saved = cache?.peek<Flow>({
      resource: 'flow',
      filters: { id: this.flowId },
    });
    if (saved) Object.assign(saved.value, withheld);
  }

  private setRecentExecutions(rows: any[]): void {
    this.recentExecutions = [...rows]
      .sort(
        (a, b) =>
          parseUTCDate(b.start_time).getTime() -
          parseUTCDate(a.start_time).getTime()
      )
      .slice(0, 10);
  }

  /** One page of this flow's cases, filtered by result on the server. */
  private loadCases(generation = this.flowLoadGeneration): Promise<void> {
    return this.runActivity.run(() => this.readCases(generation));
  }

  private async readCases(generation: number, passive = false): Promise<void> {
    const flowId = this.flowId;
    if (!flowId || this.runsRefused) return;
    this.casesMissed = false;
    this.casesRead?.abort();
    const controller = (this.casesRead = new AbortController());
    this.casesFailed = false;
    const filter = CASE_FILTERS.find((f) => f.id === this.casesFilter)!;
    const skip = this.casesPage * CASES_PAGE_SIZE;
    const options = {
      flowId,
      status: filter.statuses.length ? [...filter.statuses] : undefined,
    };
    const filters = { flow: flowId, result: filter.id };
    const show = (rows: any[]) => {
      this.cases = rows;
      if (!skip && filter.id === 'all') this.setRecentExecutions(rows);
    };
    // A case refusal must not dispose the independently readable definition.
    const readCases = async (part: 'page' | 'count', signal: AbortSignal) => {
      try {
        return await getFlowExecutionsPage({
          ...options,
          part,
          signal,
          ...(part === 'page' ? { limit: CASES_PAGE_SIZE, skip } : {}),
        });
      } catch (error) {
        if ([403, 404].includes(readStatus(error) ?? 0))
          throw new SectionRefused();
        throw error;
      }
    };
    const load = (signal: AbortSignal) => readCases('page', signal);
    const count = async (signal: AbortSignal) =>
      (await readCases('count', signal)).total;
    const cache = currentConsoleSession()?.cache;
    const stale = () =>
      controller.signal.aborted || generation !== this.flowLoadGeneration;
    this.casesStale = false;
    const refused = (error: unknown) =>
      error instanceof SectionRefused || readStatus(error) === 401;
    const counts = !this.runActivity.totals(passive && this.casesTotal !== null)
      ? { hit: this.casesTotal, refresh: Promise.resolve(this.casesTotal) }
      : cache
        ? readCount(
            cache,
            'flow-cases.count',
            filters,
            count,
            controller.signal
          )
        : { hit: undefined, refresh: count(controller.signal) };
    // A renewed count replaces the one on screen; it does not blank it first.
    if (!passive) this.casesTotal = counts.hit ?? null;
    const counted = counts.refresh
      .then((total) => {
        if (!stale()) this.casesTotal = total;
      })
      .catch((error) => {
        if (stale()) return;
        if (refused(error)) this.withholdRunHistory();
        else this.casesTotal = null;
      });
    try {
      const read = cache
        ? cache.read(
            { resource: 'flow-cases', filters, cursor: String(this.casesPage) },
            load,
            controller.signal
          )
        : { hit: undefined, refresh: load(controller.signal) };
      if (read.hit && !passive) show(read.hit.value.rows);
      const page = await read.refresh;
      if (stale()) return;
      if (passive && skip && this.cases) {
        // Newer runs push rows to the next page. Correct those in view only.
        const now = new Map(page.rows.map((row) => [row.id, row]));
        show(this.cases.map((row) => now.get(row.id) ?? row));
      } else show(page.rows);
      await counted;
    } catch (error) {
      if (stale()) return;
      if (refused(error)) this.withholdRunHistory();
      else if (this.cases) this.casesStale = true;
      else this.casesFailed = true;
    }
  }

  private showCases(filter: CaseFilter, page: number): void {
    const url = new URL(location.href);
    if (filter === 'all') url.searchParams.delete('state');
    else url.searchParams.set('state', filter);
    if (page === 0) url.searchParams.delete('page');
    else url.searchParams.set('page', String(page + 1));
    history.replaceState(
      { ...history.state, flowCasePlace: undefined },
      '',
      url
    );
    this._routeSearch = url.search;
    this.caseWindow.clear();
    this.caseReturn = undefined;
    this.caseFocus = undefined;
    this.casesFilter = filter;
    this.casesPage = page;
    this.cases = null;
    void this.loadCases();
  }

  private setCasesFilter(filter: CaseFilter): void {
    if (filter !== this.casesFilter || this.casesPage)
      this.showCases(filter, 0);
  }

  private setCasesPage(page: number): void {
    this.showCases(this.casesFilter, Math.max(0, page));
    void this.updateComplete.then(() => {
      const heading =
        this.renderRoot.querySelector<HTMLElement>('#cases-title');
      heading?.focus({ preventScroll: true });
      heading?.scrollIntoView({ block: 'start' });
    });
  }

  private get caseHeight(): number {
    return window.innerWidth < 768 ? 84 : 56;
  }

  private readonly measureCases = (): void => {
    if (this.caseFrame || !this.isConnected || this.consoleTab !== 'activity')
      return;
    this.caseFrame = requestAnimationFrame(() => {
      this.caseFrame = 0;
      if (!this.isConnected || !this.cases?.length) return;
      const scroller = scrollerOf(this);
      if (this.caseScroller !== scroller) {
        this.caseScroller?.removeEventListener('scroll', this.measureCases);
        this.caseScroller = scroller;
        scroller.addEventListener('scroll', this.measureCases, {
          passive: true,
        });
      }
      if (
        this.caseWindow.measure(
          this.renderRoot.querySelector('.case-list'),
          this.cases.map((row) => row.id),
          this.caseHeight
        )
      )
        this.requestUpdate();
    });
  };

  private rememberCase(event: MouseEvent, id: string): void {
    const cache = currentConsoleSession()?.cache;
    if (
      !cache ||
      !this.flowId ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.button !== 0
    )
      return;
    const link = (event.target as Element).closest('.case-link');
    if (!link) return;
    rememberCase(cache, {
      flow: this.flowId,
      filter: this.casesFilter,
      page: this.casesPage,
      id,
      scroll: scrollerOf(this).scrollTop,
      top: link.getBoundingClientRect().top,
      rows: this.caseWindow,
    });
  }

  private flowDocumentTitle = '';
  private headingAnnounced = false;

  @state() private rangeCost?: ReviewCost | null;
  private rangeRead?: AbortController;
  private rangeKey = '';

  private loadRangeCost() {
    const flow = this.flowId;
    const enabled =
      this.consolePage &&
      this.isConnected &&
      flow &&
      this.flowReady &&
      this.permissionsKnown &&
      this.canViewCost &&
      this.flow.execution_stats != null;
    const key = enabled ? flow + ':' + this.costRevision : '';
    if (key === this.rangeKey) return;
    this.rangeRead?.abort();
    this.rangeKey = key;
    this.rangeCost = undefined;
    if (!enabled || !flow) return;
    const { signal } = (this.rangeRead = new AbortController());
    const cache = currentConsoleSession()?.cache;
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const load = (s: AbortSignal) => readReviewCost(flow, 30, s, tz);
    const cached = cache?.read(
      { resource: 'flow.cost', filters: { flow, days: 30, tz } },
      load,
      signal
    );
    this.rangeCost = cached?.hit?.value;
    (cached?.refresh ?? load(signal))
      .then((value) => {
        if (
          !signal.aborted &&
          this.canViewCost &&
          cache === currentConsoleSession()?.cache
        )
          this.rangeCost = value;
      })
      .catch(() => {
        if (!signal.aborted) this.rangeCost = null;
      });
  }

  private costFact() {
    const summary = this.rangeCost?.summary;
    const metric = this.isReviewer ? summary?.per_review : summary?.per_run;
    if (this.rangeCost === undefined)
      return html`<strong><span class="stroke"></span></strong>`;
    if (metric?.mean != null)
      return html`<strong
        title=${`Last 30 days, from ${metric.counted} of ${metric.of} ${this.isReviewer ? 'reviewed pull requests' : 'runs'}`}
        >${estimated(metric.mean)}</strong
      >`;
    return html`<a
      class="fact-link"
      href=${flowTabHref(window.location.pathname, this._routeSearch, 'cost')}
      @click=${(e: MouseEvent) => {
        e.preventDefault();
        this.selectTab('cost');
      }}
      >See Cost</a
    >`;
  }

  protected updated(): void {
    this.loadRangeCost();
    this.revalidateRun();
    if (
      this.focusAfterRun &&
      this.flowReady &&
      this.permissionsKnown &&
      !this.costScope?.permissionCheck
    ) {
      this.focusAfterRun = false;
      if (document.activeElement === document.body)
        this.detailHeading()?.focus({ preventScroll: true });
    }
    if (
      this.detailAction &&
      this.flowReady &&
      (this.loadError ||
        this.flow.id !== this.detailAction.id ||
        this.flow.revision !== this.detailAction.revision)
    )
      this.dismissAction(true);
    if (
      this.flow.git_clone_config?.verification?.profile?.version === 'v1' &&
      this.verificationAccess() === undefined
    )
      void getUserProfile().catch(() => null);
    if (!this.consolePage || !this.isConnected) return;
    const label = this.flowReady && !this.loadError ? this.flow.name : '';
    this.flowDocumentTitle = pageTitle(
      this.isEditing
        ? ['Edit flow', label].filter(Boolean).join(' · ')
        : label || 'Flow'
    );
    if (document.title !== this.flowDocumentTitle)
      document.title = this.flowDocumentTitle;
    // The frame focuses a page's title once it exists. A full load can
    // render this title after the frame looked, so say when it is there.
    if (
      !this.headingAnnounced &&
      this.shadowRoot?.querySelector('.flow-head h1')
    ) {
      this.headingAnnounced = true;
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
    }
    if (this.consoleTab !== 'activity' || this.isEditing) return;
    this.measureCases();
    const place = this.caseReturn;
    if (!place || !this.flowReady || !this.cases || this.restoringCases) return;
    this.restoringCases = true;
    requestAnimationFrame(() => {
      if (!this.isConnected || this.caseReturn !== place) return;
      scrollerOf(this).scrollTop = place.scroll;
      this.measureCases();
      requestAnimationFrame(() => {
        if (!this.isConnected || this.caseReturn !== place) return;
        this.caseReturn = undefined;
        this.restoringCases = false;
        const link = this.renderRoot.querySelector<HTMLElement>(
          `[data-window="${CSS.escape(place.id)}"] .case-link`
        );
        if (link) {
          link.focus({ preventScroll: true });
          scrollerOf(this).scrollTop +=
            link.getBoundingClientRect().top - place.top;
        } else
          this.renderRoot.querySelector<HTMLElement>('#cases-title')?.focus();
      });
    });
  }

  private stopFlowUpdates(): void {
    this.unsubscribe?.();
    this.unsubscribe = undefined;
  }

  private connectToFlowUpdates() {
    // Connect to WebSocket for real-time flow execution updates
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message) => {
        if (this.runsRefused) return;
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
          // The row above is already on screen. The case list, and the
          // conversation created after its start returns, follow.
          this.runActivity.prompt();
        }

        // If this is a status update for an execution we're showing, update it
        if (message.type === 'status_update' && message.execution_id) {
          if (this.cases?.some((exec: any) => exec.id === message.execution_id))
            this.cases = this.cases.map((exec: any) =>
              exec.id === message.execution_id
                ? {
                    ...exec,
                    status: message.payload.status,
                    end_time: message.payload.end_time,
                  }
                : exec
            );
          const executionIndex = this.recentExecutions.findIndex(
            (exec: any) => exec.id === message.execution_id
          );
          if (executionIndex !== -1) {
            // Update the execution status
            // The hosted conversation moved too; refresh its chip.
            if (this.conversationsByExecution.has(message.execution_id))
              this.runActivity.prompt();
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
    const unlisten = onLiveReturn(() => {
      if (this.runsRefused) return;
      this.casesMissed = true;
      this.runActivity.prompt();
    });
    this.unsubscribe = () => {
      unsubscribe();
      unlisten();
    };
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
    const read = this.verificationRead;
    const revision = this.flow.revision;
    const current = () =>
      read === this.verificationRead && revision === this.flow.revision;
    return actionsFor(
      'flow',
      {
        id: this.flowId || '',
        name: this.flow?.name,
        is_enabled: !!this.flow?.is_enabled,
        ci_only: this.isCiOnlyReview,
        retired_at: this.flow?.retired_at ?? null,
      },
      {
        onRun: () => current() && void this.testRun(),
        onToggleEnabled: () => current() && void this.toggleFlowEnabled(),
        onDelete: () => current() && void this.deleteFlow(),
        // Retirement is part of the new console. A flow already retired
        // can be restored from either frame, so nobody is stuck with it.
        onRetire: isNewConsole()
          ? () => current() && void this.retireFlow()
          : undefined,
        onRestore: () => current() && void this.restoreFlow(),
      }
    );
  }

  private permittedFlowActions(): ResourceAction[] {
    return this.getFlowActions().filter(({ id }) => {
      if (id === 'run-now') return this.canRunFlows;
      if (id === 'delete') return this.canDeleteFlows;
      return this.canEditFlows && (id !== 'edit' || !this.consolePage);
    });
  }

  private detailAction?: DetailAction;
  private checkingRun?: RunDraft;
  private focusAfterRun = false;
  private runFocus?: number;

  private suspendRun(cache: ConsoleReadCache): void {
    const action = this.detailAction;
    const read = this.verificationRead;
    const { revision, prompt_template: prompt } = this.flow;
    const check = cache.permissionCheck;
    // A profile change can start a reread just before navigation withdraws
    // the same reader. Carry only the fields into that second check.
    const pending = this.checkingRun;
    let draft =
      check &&
      pending &&
      !pending.waiting &&
      pending.successor === undefined &&
      !this.loadError &&
      !read?.confirmed
        ? pending
        : undefined;
    if (
      this.consolePage &&
      this.showTestRunModal &&
      action?.grant === 'execute_flows' &&
      read?.confirmed &&
      read.cache === cache &&
      read.reader?.permissions?.includes('execute_flows') &&
      read.reader.permissions.includes('view_flows') &&
      this.flowLogin &&
      this.flowLogin === getConsoleReaderIdentity() &&
      this.flow.id === action.id &&
      this.flow.account_id === cache.scope.account &&
      revision !== undefined &&
      Number.isSafeInteger(revision) &&
      revision === action.revision &&
      prompt
    ) {
      const fields = this.renderRoot.querySelectorAll(
        'sl-dialog[open] sl-input'
      );
      draft = {
        id: action.id,
        revision,
        prompt,
        source: this.flow.trigger_event_source,
        login: this.flowLogin,
        reader: read.reader,
        scope: cache.scope,
        hadCost:
          check && action.costBeforeNavigation !== undefined
            ? action.costBeforeNavigation
            : read.reader.permissions.includes('view_cost'),
        navigation: getNavigation(),
        values: { ...this.testRunPlaceholders },
        focus: Array.from(fields).findIndex((field) =>
          field.matches(':focus-within')
        ),
      };
    }
    this.dismissAction(!draft);
    if (!draft) {
      if (pending || action?.grant === 'execute_flows')
        this.focusAfterRun = true;
      return;
    }
    this.checkingRun = draft;
    if (check) {
      const ticket = (draft.waiting = Symbol());
      const finish = (next?: ConsoleReadCache) => {
        if (this.checkingRun?.waiting !== ticket) return;
        this.checkingRun.waiting = undefined;
        this.checkingRun.successor = next ?? null;
        this.requestUpdate();
      };
      void check.then(finish, () => finish());
    }
  }

  private revalidateRun(): void {
    const draft = this.checkingRun;
    if (!draft || draft.waiting) return;
    const next = currentConsoleSession();
    const profile = currentUserProfile();
    const read = this.verificationRead;
    const authorized =
      this.consolePage &&
      next?.enabled &&
      (draft.successor === undefined || draft.successor === next.cache) &&
      sameScope(draft.scope, {
        ...next.cache.scope,
        accessRevision: draft.scope.accessRevision,
      }) &&
      draft.login === getConsoleReaderIdentity() &&
      profile?.permissions &&
      matchesConsoleReader(profile) &&
      next.permissions === profile.permissions &&
      this.sameFlowReader(draft.reader, profile) &&
      draft.reader.person_id === profile.person_id &&
      this.sameDraftAccess(draft.reader, profile) &&
      draft.hadCost !== profile.permissions.includes('view_cost') &&
      profile.permissions.includes('view_flows') &&
      profile.permissions.includes('execute_flows') &&
      read?.cache === next.cache &&
      read.id === draft.id &&
      read.reader === profile &&
      !this.loadError;

    // A warm hit can paint before the server confirms the revision.
    if (authorized && (!read.confirmed || !this.permissionsKnown)) return;
    this.checkingRun = undefined;
    const matches =
      authorized &&
      this.flow.account_id === draft.scope.account &&
      this.flow.revision === draft.revision &&
      this.flow.prompt_template === draft.prompt &&
      this.flow.trigger_event_source === draft.source &&
      this.flow.is_enabled &&
      !this.flow.retired_at &&
      !this.isCiOnlyReview &&
      this.canRunFlows;
    const action = matches && this.beginAction('execute_flows');
    if (!action) {
      this.focusAfterRun = true;
      return;
    }

    // A fast detail may finish before the navigation response for this
    // Cost change. Only the next navigation update can complete that pair.
    if (!draft.successor && draft.navigation === getNavigation()) {
      action.costBeforeNavigation = draft.hadCost;
      const stop = subscribeConsolePreferences(() => {
        action.costBeforeNavigation = undefined;
        stop();
      });
      action.controller.signal.addEventListener('abort', stop, { once: true });
    }
    this.testRunPlaceholders = draft.values;
    this.showTestRunModal = true;
    this.runFocus = Math.max(0, draft.focus);
  }

  private actionAllowed(action: DetailAction, profile: UserProfile): boolean {
    const session = currentConsoleSession();
    return (
      !!this.flowLogin &&
      this.flowLogin === getConsoleReaderIdentity() &&
      matchesConsoleReader(profile) &&
      action.scope === session?.cache.scope.scope &&
      this.sameFlowReader(action.reader, profile) &&
      hasPermission(profile.permissions, 'view_flows') &&
      hasPermission(profile.permissions, action.grant) &&
      hasPermission(session?.permissions, 'view_flows') &&
      hasPermission(session?.permissions, action.grant)
    );
  }

  /** An expired profile can start a read, never a queued action. */
  private actionProfileReady(): boolean {
    if (currentUserProfile()) return true;
    void getUserProfile().catch(() => null);
    showToast('Checking access. Nothing was sent. Try again.', 'warning');
    return false;
  }

  /**
   * The profile read lives 45 seconds, less than editing takes. Read it again
   * for the save a person just asked for. Only unchanged access lets that
   * press go on; returns why nothing was sent otherwise.
   */
  private async renewProfile(): Promise<string | undefined> {
    if (currentUserProfile()) return;
    const before = this.verificationRead?.reader;
    await getUserProfile().catch(() => null);
    const after = currentUserProfile();
    if (!after) return 'Could not check your access. Nothing was sent.';
    const grants = (profile: typeof after | null | undefined) =>
      JSON.stringify(profile?.permissions && [...profile.permissions].sort());
    if (
      before?.id !== after.id ||
      before.account_id !== after.account_id ||
      grants(before) !== grants(after)
    )
      return 'Your access changed. Nothing was sent. Check your changes and try again.';
  }

  /** A question, its answer and the response all belong to one detail. */
  private beginAction(grant: DetailAction['grant']): DetailAction | undefined {
    const id = this.flowId;
    const reader = this.verificationRead?.reader;
    if (!id || !reader || !this.actionProfileReady()) return;
    const action: DetailAction = {
      id,
      grant,
      reader,
      scope: currentConsoleSession()?.cache.scope.scope,
      revision: this.flow.revision,
      controller: new AbortController(),
      isCurrent: () => {
        const profile = currentUserProfile();
        return (
          this.detailAction === action &&
          this.isConnected &&
          !this.isEditing &&
          !this.isNew &&
          this.flowReady &&
          this.permissionsKnown &&
          !this.loadError &&
          this.verificationRead?.confirmed === true &&
          this.verificationRead.id === id &&
          this.verificationRead.cache === currentConsoleSession()?.cache &&
          this.flowId === id &&
          this.flow.id === id &&
          this.flow.revision === action.revision &&
          !!profile &&
          (!this.flow.account_id ||
            this.flow.account_id === profile.account_id) &&
          this.actionAllowed(action, profile)
        );
      },
    };
    this.dismissAction();
    this.detailAction = action;
    if (action.isCurrent()) return action;
    this.dismissAction();
  }

  private dismissAction(restoreFocus = false): void {
    this.checkingRun = undefined;
    this.focusAfterRun = false;
    this.runFocus = undefined;
    const action = this.detailAction;
    if (!action) return;
    this.detailAction = undefined;
    action.controller.abort();
    this.showTestRunModal = false;
    this.testRunPlaceholders = {};
    if (restoreFocus)
      void this.updateComplete.then(() => {
        if (
          this.isConnected &&
          this.flowId === action.id &&
          document.activeElement === document.body
        )
          this.detailHeading()?.focus({ preventScroll: true });
      });
  }

  private actionTrigger(id: string): HTMLElement | undefined {
    return (
      this.shadowRoot
        ?.querySelector('resource-actions')
        ?.shadowRoot?.querySelector<HTMLElement>(
          `sl-button[data-action="${id}"], sl-button[slot=trigger]`
        ) ?? undefined
    );
  }

  private detailHeading(): HTMLElement | undefined {
    return (
      this.shadowRoot?.querySelector('h1') ??
      this.shadowRoot
        ?.querySelector('view-header')
        ?.shadowRoot?.querySelector('h1') ??
      undefined
    );
  }

  /**
   * Retire this flow: nothing starts it any more, manual runs and retries
   * included, and its runs stay. The server refuses while another flow
   * depends on it and when the flow changed since this page read it.
   */
  private async retireFlow(): Promise<void> {
    if (!isNewConsole() || this.flow.retired_at) return;
    const action = this.beginAction('edit_flows');
    if (!action) return;
    const confirmed = await confirmDialog({
      signal: action.controller.signal,
      returnFocusOnCancel: this.detailHeading(),
      title: 'Retire flow',
      message: `Retire "${this.flow?.name || 'this flow'}"?`,
      detail:
        'Nothing starts it any more, manual runs included. Runs in progress finish and its history stays. Restore returns it paused.',
      confirmLabel: 'Retire flow',
      variant: 'primary',
    });
    if (
      confirmed &&
      this.detailAction === action &&
      this.actionProfileReady() &&
      action.isCurrent() &&
      !this.flow.retired_at
    )
      await this.applyLifecycle(action, 'retire');
    if (this.detailAction === action) this.dismissAction();
  }

  /** Restore a retired flow. It comes back paused and needs its own Resume. */
  private async restoreFlow(): Promise<void> {
    if (!this.flow?.retired_at) return;
    const action = this.beginAction('edit_flows');
    if (!action) return;
    await this.applyLifecycle(action, 'restore');
    if (this.detailAction === action) this.dismissAction();
  }

  private async applyLifecycle(
    action: DetailAction,
    operation: 'retire' | 'restore'
  ): Promise<void> {
    const retiring = operation === 'retire';
    const { id, isCurrent: current } = action;
    try {
      const { retireFlow, restoreFlow } = await import('../../run-groups-api');
      if (!current()) return;
      const change = retiring ? retireFlow : restoreFlow;
      const result = await change(id, action.revision ?? null, {
        isCurrent: current,
        noReplay: true,
      });
      if (!current()) return;
      this.flow = {
        ...this.flow,
        is_enabled: result.is_enabled,
        retired_at: result.retired_at,
      };
      showToast(
        retiring
          ? 'Flow retired. Its history stays.'
          : 'Flow restored. It stays paused until you resume it.',
        'success'
      );
      // Re-read so the revision and schedule state match the server.
      const fresh = await getFlow(id).catch(() => null);
      if (fresh && current()) {
        this.flow = this.currentConfiguration(fresh);
        if (this.runsRefused || fresh.execution_stats === null)
          this.withholdRunHistory();
      }
    } catch (error) {
      if (!current()) return;
      showToast(
        error instanceof Error && error.message
          ? error.message
          : retiring
            ? 'Could not retire this flow.'
            : 'Could not restore this flow.',
        'danger'
      );
    }
  }

  /** Deletes the flow this page is showing, then goes back to the list. */
  private async deleteFlow(): Promise<void> {
    const action = this.beginAction('delete_flows');
    if (!action) return;
    const confirmed = await confirmDialog({
      signal: action.controller.signal,
      returnFocusOnCancel: this.consolePage
        ? this.detailHeading()
        : this.actionTrigger('delete'),
      title: 'Delete flow',
      message: `Delete "${this.flow?.name || 'this flow'}"?`,
      detail:
        'The flow and its trigger stop immediately. Its executions, logs and artifacts are deleted too. This cannot be undone.',
      confirmLabel: 'Delete flow',
      variant: 'danger',
    });
    try {
      if (
        !confirmed ||
        this.detailAction !== action ||
        !this.actionProfileReady() ||
        !action.isCurrent()
      )
        return;
      await deleteFlow(action.id, {
        isCurrent: action.isCurrent,
        noReplay: true,
      });
      if (!action.isCurrent()) return;
      showToast(`Deleted ${this.flow?.name || 'the flow'}.`, 'success');
      Router.go('/console/flows');
    } catch (error) {
      if (!action.isCurrent()) return;
      showToast(
        readableError(error, 'Could not delete the flow. Try again.'),
        'danger'
      );
    } finally {
      if (this.detailAction === action) this.dismissAction();
    }
  }

  private get canSuggestFlowEdit(): boolean {
    return this.permissionsKnown && this.canEditFlows && !this.flow.retired_at;
  }

  private renderNativeResultError() {
    if (
      this.flow?.agent_config?.native_result !== true ||
      (this.flow.result_schema && this.flow.validate_result !== false)
    )
      return nothing;
    const message =
      'Native results require a result schema with validation enabled.';
    return html`<sl-alert variant="danger" open data-native-result-error>
      ${
        this.canSuggestFlowEdit
          ? `${message} Edit this flow to enable schema validation or disable native results.`
          : message
      }
    </sl-alert>`;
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
            : this.canSuggestFlowEdit
              ? html`None.
                  <span class="meta" data-run-limits-hint
                    >Edit the flow and set a spend or model-call limit under
                    Advanced limits to bound each run.</span
                  >`
              : 'None.'
        }
      </span>
    `;
  }

  /** A delayed detail read may refresh history but never undo a confirmed edit. */
  private currentConfiguration(flow: Flow): Flow {
    const saved = this.verificationReceipt;
    return saved?.revision &&
      flow.id === this.flowId &&
      flow.account_id === this.flow.account_id &&
      typeof flow.revision === 'number' &&
      flow.revision > 0 &&
      flow.revision < saved.revision
      ? { ...flow, ...saved }
      : flow;
  }

  /** Keep a draft during a same-reader profile refresh, without granting a write. */
  private verificationAccess(): boolean | undefined {
    const session = currentConsoleSession();
    const read = this.verificationRead;
    const reader = read?.reader;
    if (
      !this.isConnected ||
      !this.flowReady ||
      !this.permissionsKnown ||
      !read?.confirmed ||
      this.flow.retired_at ||
      this.flow.is_preset ||
      this.isEditing ||
      read.id !== this.flowId ||
      this.flowId !== this.flow.id ||
      this.flowLogin !== getConsoleReaderIdentity() ||
      read.cache?.disposed ||
      session?.cache !== read.cache ||
      !hasPermission(session?.permissions, 'view_flows') ||
      !hasPermission(session?.permissions, 'edit_flows')
    )
      return false;
    const profile = currentUserProfile();
    if (!profile) return undefined;
    return (
      !!reader?.account_id &&
      reader.account_id === this.flow.account_id &&
      matchesConsoleReader(profile) &&
      profile.id === reader.id &&
      profile.account_id === reader.account_id &&
      profile.person_id === reader.person_id &&
      !(reader.permissions && !profile.permissions) &&
      hasPermission(profile.permissions, 'view_flows') &&
      hasPermission(profile.permissions, 'edit_flows')
    );
  }

  // The profile can expire between a render and a click. Recheck on activity
  // without dispatching the write or closing the draft during the read.
  private checkVerificationAccess = (flow: Flow): boolean => {
    if (
      flow.id !== this.flow.id ||
      flow.account_id !== this.flow.account_id ||
      flow.revision !== this.flow.revision
    )
      return false;
    const allowed = this.verificationAccess();
    if (!allowed) this.requestUpdate();
    return allowed === true;
  };

  private applyVerification(event: CustomEvent<{ flow: Flow }>): void {
    const saved = event.detail.flow;
    if (
      !this.verificationAccess() ||
      !matchesVerificationUpdate(this.flow, saved)
    )
      return;
    // Only the detail read supplies activity, skip links and scoped spend.
    this.verificationReceipt = {
      revision: saved.revision,
      git_clone_config: saved.git_clone_config,
      effective_publication_policy:
        saved.effective_publication_policy ??
        this.flow.effective_publication_policy,
    };
    this.applyConfiguration(this.verificationReceipt);
    currentConsoleSession()?.cache.invalidate('flow', 'flows');
  }

  /** The link asked for the editor once; a reload must not ask again. */
  private verificationOpened(): void {
    const params = new URLSearchParams(this._routeSearch);
    params.delete('verification');
    this._routeSearch = params.size ? `?${params}` : '';
    history.replaceState(
      history.state,
      '',
      location.pathname + this._routeSearch + location.hash
    );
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
        ${
          this.flow.git_clone_config?.verification?.profile?.version === 'v1'
            ? html`<flow-verification-profile
                .flow=${this.flow}
                .editable=${this.verificationAccess()}
                .checkAccess=${this.checkVerificationAccess}
                .openEditor=${new URLSearchParams(this._routeSearch).get('verification') === 'edit'}
                @editor-opened=${this.verificationOpened}
                @flow-updated=${this.applyVerification}
              ></flow-verification-profile>`
            : nothing
        }
      </sl-card>
    `;
  }

  private get isCiOnlyReview(): boolean {
    return this.flow?.git_clone_config?.publication_mode === 'read_only';
  }

  /** A configuration response does not determine the reader's history access. */
  private applyConfiguration(changes: Partial<Flow>): void {
    this.flow = {
      ...this.flow,
      ...changes,
      execution_stats: this.flow.execution_stats,
      recent_commit_trigger_skips: this.flow.recent_commit_trigger_skips,
    };
  }

  /** A child may outlive this read while its save or conflict reload settles. */
  private reviewAccess(): (atSubmit?: boolean) => boolean {
    const read = this.verificationRead;
    const revision = this.flow.revision;
    return (atSubmit = false) =>
      read === this.verificationRead &&
      revision === this.flow.revision &&
      !this.isNew &&
      (!atSubmit || this.actionProfileReady()) &&
      this.canWriteFlow();
  }

  /** "Post review on the pull request", for read-only review flows only. */
  private renderPlatformReviewCard() {
    if (!this.isCiOnlyReview) {
      return '';
    }
    return html`<flow-platform-review-card
      .flow=${this.flow}
      .editable=${this.canEditFlows}
      .checkAccess=${this.reviewAccess()}
      @flow-updated=${(e: CustomEvent) => {
        this.applyConfiguration(e.detail.flow);
      }}
    ></flow-platform-review-card>`;
  }

  render() {
    if (this.reviewSetup) return html`<review-setup></review-setup>`;
    if (isNewConsole() && !this.flowId)
      return repeat(
        [this._routeSearch],
        (search) => search,
        (search) => html`<flow-creation .search=${search}></flow-creation>`
      );
    if (this.consolePage)
      return this.isEditing
        ? this.renderConsoleEdit()
        : this.renderConsolePage();
    if (
      !this.flowReady ||
      ((this.isNew || this.isEditing) && !this.permissionsKnown)
    ) {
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

    // Direct links bypass the action menu. Check the same rights before
    // mounting a writable trigger, including a saved project restriction.
    if (this.isNew && !this.canCreateFlows)
      return html`<p role="alert">
        You cannot create flows. <a href="/console/flows">Open flows</a>
      </p>`;
    if (!this.isNew && (!this.canEditFlows || this.flow.retired_at))
      return this.renderEditDenied();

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
          const items = await REFERENCE_LIST_FETCHERS[list](this.flow);
          if (generation === this.flowLoadGeneration) {
            this.assignReferenceList(list, items);
            // Empty sync results are recoverable without a background poll.
            if (
              list === 'organizations' &&
              this.flow.trigger_organization_id &&
              !items.some((org) => org.id === this.flow.trigger_organization_id)
            )
              failed.add(list);
          }
        } catch (error) {
          console.error(
            `Failed to load ${REFERENCE_LIST_LABELS[list]} for the flow page:`,
            error
          );
          const loaded = (error as { loaded?: any[] }).loaded;
          if (loaded && generation === this.flowLoadGeneration)
            this.assignReferenceList(list, loaded);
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
    void this.loadFlowData();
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
    if (this.flow.execution_stats === null) return nothing;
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
      <summary>
        ${this.consolePage && this.canEditFlows ? 'Governance and review scope' : 'Governance'}
      </summary>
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
      ${
        this.canEditFlows
          ? html`<flow-review-grant
              .flowId=${this.flowId}
              .checkAccess=${this.reviewAccess()}
              .loadFlows=${this.isEditing ? this.loadEditorFlows : getAllFlowSummaries}
            ></flow-review-grant>`
          : nothing
      }`;
  }

  /** Employee flows run as a managed agent, whose settings fill gaps. */
  private flowRunsAsAgent(): boolean {
    const trigger = (this.flow as any).trigger_config;
    const agentConfig = (this.flow as any).agent_config;
    return Boolean(trigger?.employee_events && agentConfig?.target_agent_id);
  }

  // ── New console: the tabbed flow page ────────────────────────────────

  private get consoleTab(): FlowTab {
    return flowTabFromSearch(this._routeSearch);
  }

  private selectTab(tab: FlowTab, focus = false): void {
    if (tab === this.consoleTab) return;
    this.caseReturn = undefined;
    this.restoringCases = false;
    this.caseFocus = undefined;
    // The tab is part of the address, so a shared link and a reload keep it.
    // Replace, as the agent page does: a tab switch is not a page in history,
    // and nothing is read again.
    const href = flowTabHref(window.location.pathname, this._routeSearch, tab);
    window.history.replaceState(
      window.history.state,
      '',
      `${href}${window.location.hash}`
    );
    this._routeSearch = new URL(href, window.location.origin).search;
    this.requestUpdate();
    if (focus)
      void this.updateComplete.then(() =>
        this.shadowRoot
          ?.querySelector<HTMLElement>(`[data-flow-tab="${tab}"]`)
          ?.focus()
      );
  }

  private onTabKey(event: KeyboardEvent): void {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    const ids = FLOW_TABS.map((t) => t.id);
    const index = ids.indexOf(this.consoleTab);
    const last = ids.length - 1;
    const next =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? last
          : event.key === 'ArrowLeft'
            ? index <= 0
              ? last
              : index - 1
            : index >= last
              ? 0
              : index + 1;
    this.selectTab(ids[next]!, true);
  }

  private get isReviewer(): boolean {
    return Boolean(
      (
        this.flow.git_clone_config as
          { review_publication?: { required?: boolean } } | undefined
      )?.review_publication?.required
    );
  }

  private get isInteractive(): boolean {
    return Boolean(
      (this.flow.agent_config?.interactive as { enabled?: boolean } | undefined)
        ?.enabled
    );
  }

  private renderCrumb(current: string) {
    const flows: CrumbLink = {
      label: 'Flows',
      href: consoleHref('/console/flows'),
      open: (event) => backToFlows(event, this.flowId || ''),
    };
    return current === 'Flow'
      ? pageCrumb([flows], this.flow.name || 'Flow')
      : pageCrumb(
          [
            flows,
            {
              label: this.flow.name || 'Flow',
              href: `/console/flows/${encodeURIComponent(this.flowId || '')}`,
            },
          ],
          current
        );
  }

  /**
   * Header: name, state chip and one sentence naming trigger and runner.
   * The primary action is Edit flow, or Open runs for a reader; Run, Pause,
   * Retire and Delete stay in More.
   */
  private renderConsoleHeader(loading: boolean) {
    const state = flowState(this.flow);
    const stroke = html`<span class="stroke" aria-hidden="true"></span>`;
    const canEdit =
      (this.canEditFlows || !this.permissionsKnown) && !this.flow.retired_at;
    const runsHref = consoleHref(
      `/console/flows/executions?flow_id=${encodeURIComponent(this.flowId || '')}&range=all`
    );
    return html`<div class="page-top">
      ${this.renderCrumb('Flow')}
      <header class="flow-head page-head">
        <div class="flow-title">
          <h1 tabindex="-1" data-testid="flow-title">
            ${loading ? html`Flow ${stroke}` : this.flow.name}
          </h1>
          <p class="flow-sentence page-state" data-testid="flow-sentence">
            ${
              loading
                ? stroke
                : html`<span data-testid="flow-state"
                      >${statusBadge(state, flowStateVariant(state))}</span
                    >
                    ·
                    ${flowHeaderSentence(this.flow, this.getTriggerSummary().label, this.pinnedRunner)}`
            }
          </p>
        </div>
        <div class="flow-actions page-actions">
          ${
            loading || !this.permissionsKnown
              ? html`<sl-button disabled caret aria-hidden="true"
                  >More</sl-button
                >`
              : html`<resource-actions
                  menu-only
                  menu-label="More"
                  data-testid="flow-more"
                  .actions=${this.permittedFlowActions()}
                ></resource-actions>`
          }
          ${
            this.isInteractive && this.canRunFlows && !loading
              ? html`<sl-button
                  @click=${() => {
                    this.showConversationStart = true;
                  }}
                  >Start conversation</sl-button
                >`
              : nothing
          }
          ${
            canEdit
              ? html`<sl-button
                  variant="primary"
                  data-testid="flow-primary"
                  ?disabled=${loading || !this.permissionsKnown}
                  href=${`/console/flows/${encodeURIComponent(this.flowId || '')}?edit=true`}
                  >Edit flow</sl-button
                >`
              : this.flow.execution_stats === null
                ? nothing
                : html`<sl-button
                    variant="primary"
                    data-testid="flow-primary"
                    href=${runsHref}
                    >Open runs</sl-button
                  >`
          }
        </div>
      </header>
      ${this.renderConsoleTabs()}
    </div>`;
  }

  private renderConsoleTabs() {
    const current = this.consoleTab;
    return html`<nav
      class="flow-tabs page-tabs"
      role="tablist"
      aria-label="Flow views"
      @keydown=${this.onTabKey}
    >
      ${FLOW_TABS.map(
        (tab) =>
          html`<button
            role="tab"
            id=${`flow-tab-${tab.id}`}
            data-flow-tab=${tab.id}
            aria-controls="flow-tabpanel"
            aria-selected=${tab.id === current ? 'true' : 'false'}
            tabindex=${tab.id === current ? 0 : -1}
            @click=${() => this.selectTab(tab.id)}
          >
            ${tab.label}
          </button>`
      )}
    </nav>`;
  }

  private renderNeighbours(loading: boolean) {
    const tracker = this.trackers.find(
      (t: any) => t.id === this.flow.trigger_event_source
    );
    const agent = this.longRunningAgents.find(
      (a: any) =>
        a.id ===
        (this.flow.agent_config as Record<string, unknown> | undefined)
          ?.target_agent_id
    );
    const rows = loading
      ? []
      : flowNeighbours(this.flow, {
          tracker: tracker?.name,
          agent: agent?.display_name || agent?.name,
          model: this.flow.ai_model_name || undefined,
          runner: this.pinnedRunner || undefined,
        });
    return html`<aside class="flow-related" aria-label="Related">
      <h2>Related</h2>
      ${
        loading
          ? [1, 2, 3, 4].map(
              () =>
                html`<span class="related-row" data-skeleton-row
                  ><span class="stroke" aria-hidden="true"></span
                ></span>`
            )
          : rows.map(
              (row) =>
                html`<a
                  class="related-row"
                  href=${row.href}
                  data-neighbour=${row.kind}
                  ><sl-icon name=${row.icon} aria-hidden="true"></sl-icon
                  ><span class="grow">${row.label}</span
                  ><sl-icon name="chevron-right" aria-hidden="true"></sl-icon
                ></a>`
            )
      }
      ${
        loading
          ? nothing
          : html`<a
              class="related-row"
              data-neighbour="runs"
              href=${consoleHref(`/console/flows/executions?flow_id=${encodeURIComponent(this.flowId || '')}&range=all`)}
              ><sl-icon name="play" aria-hidden="true"></sl-icon
              ><span class="grow">All runs of this flow</span
              ><sl-icon name="chevron-right" aria-hidden="true"></sl-icon
            ></a>`
      }
      ${
        !loading && this.flow.execution_stats?.first_execution_id
          ? html`<a
              class="related-row"
              data-first-case
              href=${consoleHref(`/console/flows/executions/${encodeURIComponent(this.flow.execution_stats.first_execution_id)}`)}
              ><sl-icon name="clock-history" aria-hidden="true"></sl-icon
              ><span class="grow">First run</span
              ><sl-icon name="chevron-right" aria-hidden="true"></sl-icon
            ></a>`
          : nothing
      }
      ${
        this.isInteractive && !loading && this.flow.execution_stats !== null
          ? html`<a
              class="related-row"
              href="#flow-conversations"
              data-neighbour="conversations"
              ><sl-icon name="chat-left-text" aria-hidden="true"></sl-icon
              ><span class="grow">Conversations</span
              ><sl-icon name="chevron-right" aria-hidden="true"></sl-icon
            ></a>`
          : nothing
      }
    </aside>`;
  }

  /** The unfiltered last ten, independent of the page and result filter. */
  private recentFacts() {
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
    return { finished, failed, average, lastSuccess };
  }

  /** Trigger, model and cost per review in one row of facts. */
  private renderFacts(loading: boolean) {
    const stroke = html`<span class="stroke" aria-hidden="true"></span>`;
    const projects = loading
      ? ''
      : gitLabProjectSummary(this.flow.trigger_config);
    const stats = this.flow.execution_stats;
    const runs = stats?.runs;
    const failed = stats?.failed;
    // A saved definition can withhold history while its case page refreshes.
    const {
      finished,
      average,
      lastSuccess,
      failed: lastFailed,
    } = stats === null
      ? { finished: [], average: null, lastSuccess: undefined, failed: 0 }
      : this.recentFacts();
    // The cost beside it covers the last 30 days; an older server sends only
    // the whole history, which is then named as such.
    const recent = stats?.recent_runs != null && stats?.recent_failed != null;
    const rateRuns = (recent ? stats?.recent_runs : runs) ?? 0;
    const rateFailed = recent ? stats?.recent_failed : failed;
    const period = recent
      ? `last ${stats?.recent_days ?? 30} days`
      : 'all runs';
    return html`<section
      class="flow-facts"
      data-testid="flow-facts"
      ?data-skeleton-facts=${loading}
    >
      <div>
        <span class="fact-label">Trigger</span>
        <strong title=${loading ? nothing : this.getTriggerSummary().title}
          >${loading ? stroke : this.getTriggerSummary().label}</strong
        >
        ${projects ? html`<span class="fact-label">GitLab project IDs · ${projects}</span>` : nothing}
      </div>
      <div>
        <span class="fact-label">Model</span>
        <strong
          >${
            loading
              ? stroke
              : this.flow.ai_model_id
                ? this.flow.ai_model_name ||
                  this.getModelName(this.flow.ai_model_id)
                : 'Runner default'
          }</strong
        >
      </div>
      <div>
        <span class="fact-label"
          >Runs${loading || (!recent && runs == null) ? nothing : `, ${period}`}</span
        >
        <strong
          >${loading ? stroke : recent ? formatCountExact(rateRuns) : runs == null ? '—' : formatCountExact(runs)}</strong
        >
        ${
          !loading && recent && runs != null
            ? html`<span class="fact-label" data-testid="flow-all-runs"
                >${formatCountExact(runs)} in all</span
              >`
            : nothing
        }
      </div>
      <div>
        <span class="fact-label"
          >Failure
          rate${loading || (!recent && runs == null) ? nothing : `, ${period}`}</span
        >
        <strong
          title=${rateRuns > 0 ? `${rateFailed} failed out of ${rateRuns} runs` : nothing}
        >
          ${loading ? stroke : rateRuns > 0 && rateFailed != null ? (rateFailed / rateRuns).toLocaleString(undefined, { style: 'percent', maximumFractionDigits: 1 }) : recent ? 'No runs' : '—'}
        </strong>
        ${
          !loading && finished.length
            ? html`<span class="fact-label" data-testid="flow-last-runs"
                >${lastFailed} of the last ${finished.length} finished
                ${finished.length === 1 ? 'run' : 'runs'} failed</span
              >`
            : nothing
        }
      </div>
      <div title="Finished cases among the ten most recent runs">
        <span class="fact-label">Avg duration</span>
        <strong
          >${loading ? stroke : average === null ? '—' : flowDurationText(average)}</strong
        >
      </div>
      <div title="Most recent success among the last ten runs">
        <span class="fact-label">Last success</span>
        <strong
          >${loading ? stroke : lastSuccess?.start_time ? html`<time datetime=${lastSuccess.start_time} title=${formatLocalDateTime(lastSuccess.start_time)}>${formatRelativeTime(lastSuccess.start_time)}</time>` : '—'}</strong
        >
      </div>
      ${
        !this.permissionsKnown || (this.canViewCost && stats !== null)
          ? html`<div>
              <span class="fact-label"
                >${this.isReviewer ? 'Cost per review' : 'Cost per run'}</span
              >
              ${
                loading || !this.permissionsKnown
                  ? html`<strong>${stroke}</strong>`
                  : this.costFact()
              }
            </div>`
          : nothing
      }
    </section>`;
  }

  private emptyCasesMessage(): string {
    if (this.flow.retired_at)
      return 'This flow is retired. No new runs can start.';
    if (!this.flow.is_enabled)
      return 'This flow is paused. Automatic runs are on hold.';
    return this.scheduleNever
      ? 'The schedule of this flow never fires, so it will not start on its own.'
      : 'This flow is waiting for its first matching event.';
  }

  private renderCases(loading = false) {
    if (!loading && this.flow.execution_stats === null)
      return html`<section
        class="flow-card cases"
        aria-labelledby="cases-title"
        data-testid="recent-cases"
      >
        <div class="cases-head">
          <h2 id="cases-title" tabindex="-1">Recent cases</h2>
        </div>
        <p class="case-note">Run history unavailable.</p>
      </section>`;
    const rows = loading ? null : this.cases;
    const failed = !loading && this.casesFailed;
    const filter = CASE_FILTERS.find((f) => f.id === this.casesFilter)!;
    const total = this.casesTotal;
    const showCost = this.canViewCost;
    const hasNext =
      rows !== null &&
      (total === null
        ? rows.length === CASES_PAGE_SIZE
        : (this.casesPage + 1) * CASES_PAGE_SIZE < total);
    return html`<section
      class="flow-card cases"
      aria-labelledby="cases-title"
      aria-busy=${rows === null && !failed ? 'true' : 'false'}
      data-testid="recent-cases"
    >
      <div class="cases-head">
        <div>
          <h2 id="cases-title" tabindex="-1">Recent cases</h2>
        </div>
        <div class="case-filters" role="group" aria-label="Filter by result">
          ${CASE_FILTERS.map(
            (f) =>
              html`<button
                type="button"
                ?disabled=${loading}
                data-case-filter=${f.id}
                aria-pressed=${f.id === this.casesFilter ? 'true' : 'false'}
                @click=${() => this.setCasesFilter(f.id)}
              >
                ${f.label}
              </button>`
          )}
        </div>
      </div>
      ${this.casesStale ? html`<p class="case-note" role="status">Showing saved cases. <sl-button size="small" @click=${() => void this.loadCases()}>Retry</sl-button></p>` : nothing}
      ${
        failed
          ? html`<p class="case-note" role="alert">
              Could not read the cases.
              <sl-button size="small" @click=${() => void this.loadCases()}
                >Retry</sl-button
              >
            </p>`
          : rows === null
            ? pendingCaseRows()
            : rows.length === 0
              ? html`<p class="case-note" data-testid="cases-empty">
                  ${
                    this.casesPage > 0
                      ? html`No cases on this page.
                          <button @click=${() => this.setCasesPage(0)}>
                            First page
                          </button>`
                      : filter.id === 'all'
                        ? html`${this.emptyCasesMessage()}
                            <a
                              href=${flowTabHref(window.location.pathname, this._routeSearch, 'setup')}
                              @click=${(event: MouseEvent) => {
                                event.preventDefault();
                                this.selectTab('setup');
                              }}
                              >Check trigger</a
                            >`
                        : html`No ${filter.label.toLowerCase()} cases.
                            <button
                              @click=${() => {
                                this.setCasesFilter('all');
                                this.renderRoot
                                  .querySelector<HTMLElement>(
                                    '[data-case-filter=all]'
                                  )
                                  ?.focus();
                              }}
                            >
                              Clear filter
                            </button>`
                  }
                </p>`
              : html`<div class="case-list" role="list">
                  ${this.caseWindow.render(
                    rows,
                    (exec: any) => exec.id,
                    this.caseHeight,
                    [this.caseFocus ?? null],
                    (exec: any, index: number) =>
                      html`<div
                        class="case-row"
                        role="listitem"
                        data-window=${exec.id}
                        aria-posinset=${this.casesPage * CASES_PAGE_SIZE + index + 1}
                        aria-setsize=${total ?? -1}
                        @focusin=${() => {
                          this.caseFocus = exec.id;
                        }}
                        @focusout=${() => {
                          this.caseFocus = undefined;
                        }}
                        @click=${(event: MouseEvent) => this.rememberCase(event, exec.id)}
                      >
                        <div class="case-subject">
                          ${renderExecutionSubject(
                            exec,
                            consoleHref(
                              `/console/flows/executions/${encodeURIComponent(exec.id)}`
                            )
                          )}
                          ${renderPrecheckSkipLine(exec)}
                        </div>
                        ${statusBadge(executionStatusLabel(exec.status), this.getStatusVariant(exec.status))}
                        <span
                          class="case-time"
                          title=${formatLocalDateTime(exec.start_time)}
                          ><span
                            >${exec.status === 'FAILED' && runCause(exec) ? html`<span data-testid="case-cause">${failureCategoryChipLabel(runCause(exec))}</span> · ` : nothing}${formatRelativeTime(exec.start_time)}${executionDurationText(exec) ? html` · ${executionDurationText(exec)}` : nothing}</span
                          >${
                            !this.permissionsKnown && exec.status !== 'SKIPPED'
                              ? html`<span class="case-cost" aria-hidden="true"
                                  ><span class="stroke"></span
                                ></span>`
                              : showCost && exec.status !== 'SKIPPED'
                                ? html`<span class="case-cost"
                                    >${
                                      exec.estimated_cost == null
                                        ? 'Not priced'
                                        : `${formatUsd(Number(exec.estimated_cost))} ${exec.cost_is_partial ? 'subtotal' : 'est.'}`
                                    }</span
                                  >`
                                : nothing
                          }</span
                        >
                      </div>`
                  )}
                </div>`
      }
      ${
        rows?.length
          ? html`<footer class="cases-foot">
              <span class="case-count" role="status" data-testid="cases-count"
                >${rows === null ? '' : casesRangeText(this.casesPage, rows.length, total)}</span
              >
              <span class="pager">
                <sl-button
                  size="small"
                  ?disabled=${this.casesPage === 0 || rows === null}
                  @click=${() => this.setCasesPage(this.casesPage - 1)}
                  >Previous</sl-button
                >
                <sl-button
                  size="small"
                  ?disabled=${!hasNext}
                  @click=${() => this.setCasesPage(this.casesPage + 1)}
                  >Next</sl-button
                >
              </span>
            </footer>`
          : nothing
      }
    </section>`;
  }

  private renderActivityTab() {
    return html`
      ${
        this.isInteractive && this.flow.execution_stats !== null
          ? html`<flow-conversation-list
              id="flow-conversations"
              .flowId=${this.flowId || ''}
            ></flow-conversation-list>`
          : nothing
      }
      ${this.renderFailingSince()} ${this.renderCases()}
      ${this.renderSkippedTriggers()}
      ${
        this.flow.execution_stats?.has_ci_health
          ? html`<flow-ci-health-card
              .flowId=${this.flowId || ''}
            ></flow-ci-health-card>`
          : nothing
      }
    `;
  }

  private renderSetupTab() {
    return html`
      <p class="flow-revision" data-testid="flow-revision">
        ${
          typeof this.flow.revision === 'number'
            ? `Revision ${this.flow.revision}.`
            : nothing
        }
        Future runs use these settings. Existing runs keep their original
        inputs.
      </p>
      ${this.renderDetailsCard()} ${this.renderPromptCards()}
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
      ${this.renderCheckoutCards()}
    `;
  }

  private renderAccessTab() {
    const tools = (this.flow.allowed_mcp_tools ?? []) as Array<
      Record<string, string> | string
    >;
    const names = tools.map((tool) =>
      typeof tool === 'string' ? tool : tool.tool_name || tool.name || ''
    );
    return html`
      <capability-extension
        name="resource-access"
        style="display: contents;"
        .context=${{ kind: 'flow', resourceId: this.flowId ?? '' }}
      ></capability-extension>
      <section class="flow-card" data-testid="flow-tools">
        <h2>Tools</h2>
        ${
          names.length
            ? html`<p class="meta">
                  A run may call ${names.length}
                  tool${names.length === 1 ? '' : 's'}; the gateway refuses any
                  other. Rules still hold or refuse each call.
                </p>
                <ul class="tool-list">
                  ${names.map((name) => html`<li><code>${name}</code></li>`)}
                </ul>`
            : html`<p class="meta">
                This flow lists no tools, so a run reaches only the built-in
                defaults.
              </p>`
        }
        ${
          this.flow.allowed_mcp_servers?.length
            ? html`<p class="meta">
                Servers: ${this.flow.allowed_mcp_servers.join(', ')}
              </p>`
            : nothing
        }
      </section>
      <section class="flow-card" data-testid="flow-runner">
        <h2>Runner</h2>
        <p>
          ${flowHeaderSentence(this.flow, '', this.pinnedRunner)}
          <a href=${consoleHref('/console/runners')}>Open Runners</a>
        </p>
      </section>
      ${this.renderGovernanceDisclosure()}
    `;
  }

  private get lifetimeCost() {
    const stats = this.flow.execution_stats;
    return this.canViewCost
      ? flowPrice(stats?.estimated_cost, stats?.unpriced_requests)
      : nothing;
  }

  private renderCostTab() {
    const stats = this.flow.execution_stats;
    const total = Number(stats?.total_execs || 0);
    if (!this.permissionsKnown)
      return html`<section class="flow-card" aria-busy="true">
        <span class="stroke"></span>
      </section>`;
    if (!this.canViewCost || !stats)
      return html`<p class="meta">Cost is outside your access.</p>`;
    const cost = this.lifetimeCost;
    return html`
      <review-cost
        class="flow-card"
        ranged
        .reviewer=${this.isReviewer}
        .flowId=${this.flowId || ''}
      >
        <section slot="lifetime" data-testid="flow-run-cost">
          All runs, all time
          <p>
            ${cost === nothing ? 'Cost unavailable' : cost} over
            ${formatCount(total)} run${total === 1 ? '' : 's'}.
          </p>
          <p class="meta">
            Only priced model calls count toward the total. A case may show its
            saved estimate when metering is unavailable.
            <a
              href=${consoleHref(
                `/console/spend?flow=${encodeURIComponent(this.flowId || '')}`
              )}
              >Open Spend</a
            >
          </p>
        </section></review-cost
      >
    `;
  }

  private renderConsoleProblem() {
    const noAccess = this.loadProblem === 'no-access';
    return html`<div class="flow-page">
      <div class="page-top">
        ${this.renderCrumb('Flow')}
        <header class="page-head"><h1 tabindex="-1">Flow</h1></header>
      </div>
      <section class="flow-card" role="alert" data-flow-load-error>
        ${
          noAccess
            ? html`<p>This flow is outside your access.</p>
                <p class="meta">Ask an admin for access.</p>`
            : html`<p>Could not read the flow.</p>
                <sl-button size="small" @click=${this.retryLoad}
                  >Try again</sl-button
                >`
        }
      </section>
    </div>`;
  }

  /**
   * The flow page in the new console. Title, tabs, neighbour slots and the
   * receipt slots paint at once; content fills in place.
   */
  private renderConsolePage() {
    if (this.loadError) return this.renderConsoleProblem();
    const loading = !this.flowReady;
    const requested = new URLSearchParams(this._routeSearch).get('revision');
    if (
      !loading &&
      requested !== null &&
      requested !== String(this.flow.revision)
    ) {
      return html`<div class="flow-page" role="status">
        <h1>${this.flow.name}</h1>
        <p>
          ${/^[0-9]{1,16}$/.test(requested) ? 'Revision ' + requested : 'This revision'}
          is unavailable. Return to the proposal for the recorded changes and
          decision.
        </p>
        <a href=${'/console/flows/' + encodeURIComponent(this.flowId!)}
          >Open current flow</a
        >
        <a href="/console/flows/proposals">Proposals</a>
      </div>`;
    }
    const tab = this.consoleTab;
    return html`
      ${keyed(this.costScope, this.renderFlowDialogs())}
      <div class="flow-page" aria-busy=${loading ? 'true' : 'false'}>
        ${this.renderConsoleHeader(loading)} ${this.renderFacts(loading)}
        <div class="flow-grid">
          <div
            class="flow-main"
            id="flow-tabpanel"
            role="tabpanel"
            aria-labelledby=${`flow-tab-${tab}`}
          >
            ${
              this.flow.retired_at && !loading
                ? html`<sl-alert variant="neutral" open data-retired>
                    <sl-icon slot="icon" name="archive"></sl-icon>
                    This flow is retired. Nothing starts it, manual runs
                    included, and its history stays. Restore returns it paused.
                  </sl-alert>`
                : nothing
            }
            ${
              loading
                ? nothing
                : html`${this.renderReferenceDataWarning()}
                  ${this.renderConfigWarnings()}
                  ${this.renderNativeResultError()}`
            }
            ${
              loading
                ? html`${this.renderCases(true)}`
                : tab === 'setup'
                  ? this.renderSetupTab()
                  : tab === 'access'
                    ? this.renderAccessTab()
                    : tab === 'cost'
                      ? this.renderCostTab()
                      : this.renderActivityTab()
            }
          </div>
          ${this.renderNeighbours(loading)}
        </div>
      </div>
    `;
  }

  // ── New console: Edit flow in three steps ─────────────────────────────

  private resetEdit(): void {
    this.editRead?.abort();
    this.editStep = 1;
    this.editReview = null;
    this.editBusy = false;
    this.editError = '';
    this.editStale = false;
    this.editSaving = false;
    this.savedRevision = null;
    this.editDraft = null;
    this.editOriginal = undefined;
    this.editMarkSaved = undefined;
    this.editBaseRevision = undefined;
  }

  /** The revision the draft is compared with; moves only on Compare again. */
  private editBaseRevision?: number | null;

  /** Step 1 → 2: keep the draft and ask the server what it changes. */
  private reviewEdit(event: CustomEvent): void {
    if (!this.canEditFlows || this.editSaving || this.editStep !== 1) return;
    this.editDraft = flowEditChanges(
      this.editOriginal ?? this.flow,
      event.detail.flow
    );
    this.editMarkSaved = event.detail.markSaved;
    if (this.editBaseRevision === undefined)
      this.editBaseRevision = this.flow?.revision ?? null;
    this.editStep = 2;
    void this.runEditPreview();
    void this.updateComplete.then(() =>
      this.shadowRoot?.querySelector<HTMLElement>('.edit-step-title')?.focus()
    );
  }

  private async runEditPreview(): Promise<void> {
    const flowId = this.flowId;
    if (!flowId || !this.editDraft) return;
    this.editRead?.abort();
    const controller = (this.editRead = new AbortController());
    this.editBusy = true;
    this.editChanged = false;
    this.editReview = null;
    this.editError = '';
    this.editStale = false;
    try {
      const review = await previewFlowEdit(
        flowId,
        this.editDraft,
        this.editBaseRevision,
        controller.signal
      );
      if (controller.signal.aborted) return;
      if (
        review.revision == null ||
        review.revision !== this.editBaseRevision
      ) {
        this.editStale = true;
        return;
      }
      this.editReview = review;
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof FlowRevisionConflictError) {
        this.editStale = true;
      } else {
        this.editReview = null;
        this.editError = readableError(
          error,
          'Could not review the change. Try again.'
        );
      }
    } finally {
      if (!controller.signal.aborted) this.editBusy = false;
    }
  }

  /** Renew the profile for a press in the review step; say so if it fails. */
  private async renewEditAccess(): Promise<boolean> {
    const refused = await this.renewProfile();
    if (!refused) return this.canWriteFlow();
    showToast(refused, 'warning');
    return false;
  }

  /**
   * Flow changed under the draft: read the latest revision and compare the
   * same draft with it. Someone else's change then shows in What changes,
   * so nothing is overwritten unseen.
   */
  private async compareEdit(): Promise<void> {
    const flowId = this.flowId;
    if (!flowId) return;
    if (this.editStep !== 2 || this.editSaving) return;
    if (!(await this.renewEditAccess())) return;
    if (this.editStep !== 2 || this.editSaving) return;
    if (this.editStale) {
      this.editRead?.abort();
      const controller = (this.editRead = new AbortController());
      try {
        const fresh = await getFlow(flowId);
        if (controller.signal.aborted || flowId !== this.flowId) return;
        this.editOriginal = fresh;
        this.editBaseRevision = fresh?.revision ?? null;
      } catch {
        if (controller.signal.aborted) return;
        this.editError = 'Could not read the flow. Try again.';
        return;
      }
    }
    await this.runEditPreview();
  }

  private get canSaveEdit(): boolean {
    return Boolean(
      this.canEditFlows &&
      this.editReview &&
      this.editReview.revision != null &&
      this.editReview.revision === this.editBaseRevision &&
      this.editReview.changes.length &&
      this.editDraft &&
      Object.keys(this.editDraft).length &&
      !this.editBusy &&
      !this.editStale &&
      !this.editError &&
      !this.editSaving
    );
  }

  /** Step 2 → 3: the conditional save, then read the revision back. */
  private async saveEdit(): Promise<void> {
    const flowId = this.flowId;
    const draft = this.editDraft;
    if (!flowId || !draft || !this.canSaveEdit) return;
    if (!(await this.renewEditAccess())) return;
    // The page can move on, or a second press can win, during that read.
    if (flowId !== this.flowId || draft !== this.editDraft || !this.canSaveEdit)
      return;
    const read = this.verificationRead;
    const revision = this.editBaseRevision;
    if (revision == null) return;
    this.editSaving = true;
    this.editChanged = false;
    const controller = (this.editRead = new AbortController());
    try {
      const freshReview = await previewFlowEdit(
        flowId,
        draft,
        revision,
        controller.signal
      );
      if (
        controller.signal.aborted ||
        read !== this.verificationRead ||
        !this.canWriteFlow() ||
        this.editStep !== 2 ||
        this.editDraft !== draft
      )
        return;
      if (freshReview.revision !== revision) {
        this.editStale = true;
        return;
      }
      if (!sameSetting(this.editReview, freshReview)) {
        this.editReview = freshReview;
        this.editChanged = true;
        return;
      }
      const saved = await updateFlow(flowId, draft, {
        revision,
        noReplay: true,
      });
      if (controller.signal.aborted || !this.canWriteFlow()) return;
      this.editMarkSaved?.();
      currentConsoleSession()?.cache.invalidate('flow', 'flows');
      // Only the conditional PUT receipt identifies our write. A subsequent
      // GET can already be another editor's revision.
      this.savedRevision =
        typeof saved?.revision === 'number' ? saved.revision : null;
      this.editStep = 3;
      void this.updateComplete.then(() =>
        this.shadowRoot?.querySelector<HTMLElement>('.edit-step-title')?.focus()
      );
    } catch (error) {
      if (controller.signal.aborted || !this.canWriteFlow()) return;
      this.editReview = null;
      if (error instanceof FlowRevisionConflictError) this.editStale = true;
      else
        this.editError = readableError(
          error,
          'Could not save. Your changes are still here.'
        );
    } finally {
      if (!controller.signal.aborted) this.editSaving = false;
    }
  }

  private renderGitLabReview(): TemplateResult | typeof nothing {
    if (!this.editReview || !this.editDraft) return nothing;
    const before = gitLabProjectSummary(this.editOriginal?.trigger_config);
    const after =
      'trigger_config' in this.editDraft
        ? gitLabProjectSummary(this.editDraft.trigger_config)
        : before;
    if (after === '' && before === '') return nothing;
    return html`<p class="gitlab-projects">
      ${
        after === ''
          ? html`This change removes the GitLab project ID filter (${before}).`
          : html`GitLab project IDs · <strong>${after}</strong>`
      }
    </p>`;
  }

  private canOpenFlow(flow: Flow): boolean {
    const read = this.verificationRead;
    const session = currentConsoleSession();
    const profile = currentUserProfile();
    return (
      !!this.flowId &&
      !!this.flowLogin &&
      this.flowLogin === getConsoleReaderIdentity() &&
      read?.id === this.flowId &&
      read.cache === session?.cache &&
      !read.cache?.disposed &&
      hasConsoleIdentity(profile) &&
      read.reader === profile &&
      matchesConsoleReader(profile) &&
      hasPermission(profile.permissions, 'view_flows') &&
      hasPermission(session?.permissions, 'view_flows') &&
      flow?.id === this.flowId &&
      flow.account_id === profile.account_id
    );
  }

  private renderEditDenied(): TemplateResult {
    return html`<p role="alert">
      This flow cannot be edited.
      ${
        this.verificationRead?.confirmed && this.canOpenFlow(this.flow)
          ? html`<a
              class="open-flow"
              href=${consoleHref(`/console/flows/${encodeURIComponent(this.flowId!)}`)}
              >Open flow</a
            >`
          : nothing
      }
    </p>`;
  }

  private renderConsoleEdit() {
    const loading = !this.permissionsKnown || !this.flowReady;
    const requested = new URLSearchParams(this._routeSearch).get('revision');
    if (
      !loading &&
      (this.loadError ||
        (requested !== null && requested !== String(this.flow.revision)))
    )
      return this.renderConsolePage();
    if (
      !loading &&
      !this.loadError &&
      (!this.canEditFlows || this.flow.retired_at)
    )
      return this.renderEditDenied();
    const step = this.editStep;
    const draft = this.editDraft;
    const currentReview = () =>
      this.editStep === 2 && this.editDraft === draft && !this.editSaving;
    const flowHref = `/console/flows/${encodeURIComponent(this.flowId || '')}`;
    return html`<div class="flow-page flow-edit">
      <div class="page-top">
        ${this.renderCrumb('Edit')}
        <header class="page-head"><h1 tabindex="-1">Edit flow</h1></header>
      </div>
      ${renderFlowSteps(['Change', 'Review', 'Saved'], step)}
      ${
        loading
          ? html`<console-route-skeleton></console-route-skeleton>`
          : html`<div ?hidden=${step !== 1} data-edit-step="1">
              ${this.renderConfigWarnings()} ${this.renderForm()}
            </div>`
      }
      ${
        step === 2
          ? html`<section class="flow-card" data-edit-step="2">
              <h2 class="edit-step-title" tabindex="-1">Review the change</h2>
              ${this.renderGitLabReview()}
              ${this.editChanged ? html`<p role="alert">Access or affected resources changed. Review the new comparison before saving.</p>` : nothing}
              <flow-edit-review
                .review=${this.editReview}
                ?busy=${this.editBusy}
                ?stale=${this.editStale}
                error=${this.editError}
                flowName=${this.flow.name || 'This flow'}
                @flow-compare-again=${() => currentReview() && void this.compareEdit()}
              ></flow-edit-review>
              <footer class="edit-foot">
                <sl-button
                  ?disabled=${this.editSaving}
                  @click=${() => {
                    if (!currentReview()) return;
                    this.editRead?.abort();
                    this.editStep = 1;
                    void this.updateComplete.then(() =>
                      this.renderRoot
                        .querySelector('preloop-flow-form')
                        ?.shadowRoot?.querySelector<HTMLElement>(
                          'sl-button[type=submit]'
                        )
                        ?.focus()
                    );
                  }}
                  >Back</sl-button
                >
                <sl-button
                  variant="primary"
                  data-testid="edit-save"
                  ?disabled=${!this.canSaveEdit}
                  ?loading=${this.editSaving}
                  @click=${() => currentReview() && void this.saveEdit()}
                  >Save changes</sl-button
                >
              </footer>
            </section>`
          : nothing
      }
      ${
        step === 3
          ? html`<section class="flow-card" data-edit-step="3">
              <h2 class="edit-step-title" tabindex="-1">
                ${
                  this.savedRevision !== null
                    ? `Saved as revision ${this.savedRevision}.`
                    : 'Saved.'
                }
              </h2>
              <p data-testid="edit-waiting">
                No matching event yet. The next one runs with these settings;
                runs already started keep their original inputs.
              </p>
              <footer class="edit-foot">
                <sl-button variant="primary" href=${flowHref}
                  >Open flow</sl-button
                >
              </footer>
            </section>`
          : nothing
      }
    </div>`;
  }

  /** The Run now values dialog and the Start conversation dialog. */
  private renderFlowDialogs() {
    // Removed controls must never answer a replacement question.
    const signal = this.detailAction?.controller.signal;
    const current = () => !!signal && !signal.aborted;
    return html`
      <!-- The dialog behind Run now: the prompt needs trigger values before
           anything can start. It used to be labelled a test, which it never
           was: the run it starts is a real one. -->
      <sl-dialog
        label="Values for the trigger event"
        .open=${this.showTestRunModal}
        @sl-request-close=${() => current() && this.cancelTestRun()}
        @sl-initial-focus=${(event: Event) => {
          if (!current() || this.runFocus === undefined) return;
          const field = (
            event.currentTarget as HTMLElement
          ).querySelectorAll<HTMLElement>('sl-input')[this.runFocus];
          this.runFocus = undefined;
          if (field) {
            event.preventDefault();
            field.focus({ preventScroll: true });
          }
        }}
        @sl-after-hide=${(event: Event) => {
          const active = this.shadowRoot?.activeElement;
          if (
            this.isConnected &&
            !this.detailAction &&
            (document.activeElement === document.body ||
              active?.closest('sl-dialog') === event.target)
          )
            (this.actionTrigger('run-now') ?? this.detailHeading())?.focus({
              preventScroll: true,
            });
        }}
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
                current() &&
                this.updatePlaceholderValue(placeholder, e.target.value)}
              style="margin-bottom: 1rem;"
            ></sl-input>
          `
        )}

        <div slot="footer" style="display: flex; gap: 8px;">
          <sl-button
            variant="default"
            @click=${() => current() && this.cancelTestRun()}
          >
            Cancel
          </sl-button>
          <sl-button
            variant="primary"
            @click=${() => current() && this.submitTestRun()}
          >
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
    `;
  }

  private emptyExecutionHint(actions: readonly ResourceAction[]): string {
    if (offersAction(actions, 'restore'))
      return 'Restore it, then Resume, before starting a run.';
    if (offersAction(actions, 'resume'))
      return 'Choose Resume before starting a run.';
    if (this.flow.is_enabled && !this.flow.retired_at && this.isCiOnlyReview)
      return 'Runs start from this flow’s CI identity.';
    return offersAction(actions, 'run-now') ? 'Run now starts one.' : '';
  }

  /** Recent executions, the ten newest runs (old console). */
  private renderRecentExecutionsCard(actions: readonly ResourceAction[]) {
    const empty =
      this.flow.execution_stats === null
        ? html`<p>Execution history unavailable.</p>`
        : html`<p>No executions yet. ${this.emptyExecutionHint(actions)}</p>`;
    return html`
      <sl-card data-recent-executions>
        <div slot="header">
          <sl-icon name="clock-history"></sl-icon>
          Recent executions
        </div>
        ${
          this.flow.execution_stats === null ||
          this.recentExecutions.length === 0
            ? empty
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
                                        this.getStatusVariant(exec.status) ===
                                        'danger'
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
                            <td title=${formatLocalDateTime(exec.start_time)}>
                              <a
                                class="row-link"
                                href=${consoleHref(`/console/flows/executions/${exec.id}`)}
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
    `;
  }

  /** Commit triggers skipped because a run already exists. */
  private renderSkippedTriggers() {
    if (this.flow.execution_stats === null) return nothing;
    return html`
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
                        href=${consoleHref(`/console/flows/executions/${encodeURIComponent(skip.existing_execution_id)}`)}
                        >Open existing run</a
                      >
                    </li>
                  `
                )}
              </ul>
            </sl-card>`
          : nothing
      }
    `;
  }

  /** Flow details: agent, model, trigger, scope, limits and state. */
  private renderDetailsCard() {
    const projects = gitLabProjectSummary(this.flow.trigger_config);
    return html`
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
            projects !== ''
              ? html`
                  <span class="detail-label">GitLab project IDs</span>
                  <span class="gitlab-projects">${projects}</span>
                `
              : nothing
          }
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
              >${this.flow.retired_at ? 'Retired' : this.flow.is_enabled ? 'Enabled' : 'Paused'}</sl-badge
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
    `;
  }

  /** The prompt template and the review instructions. */
  private renderPromptCards() {
    return html`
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
                          this.promptExpanded ? 'Show less' : 'Show full prompt'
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
    `;
  }

  /** Checkout repositories and, for admins, custom commands. */
  private renderCheckoutCards() {
    return html`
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
                            this.trackers.find((t) => t.id === repo.tracker_id)
                              ?.name || repo.tracker_id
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
    `;
  }

  renderFlowDetails() {
    const actions = this.permittedFlowActions();
    return html`
      ${this.renderFlowDialogs()}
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
          <resource-actions .actions=${actions}></resource-actions>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${
            this.flow.retired_at
              ? html`<sl-alert variant="neutral" open data-retired>
                  <sl-icon slot="icon" name="archive"></sl-icon>
                  This flow is retired. Nothing starts it, manual runs included,
                  and its history stays. Restore returns it paused.
                </sl-alert>`
              : nothing
          }
          ${this.renderReferenceDataWarning()} ${this.renderConfigWarnings()}
          ${this.renderSummaryStrip()}
          ${this.isInteractive && this.flow.execution_stats !== null ? html`<flow-conversation-list .flowId=${this.flowId || ''}></flow-conversation-list>` : nothing}
          ${this.renderNativeResultError()} ${this.renderFailingSince()}
          ${
            this.canViewCost &&
            this.flow.execution_stats !== null &&
            isNewConsole() &&
            (
              this.flow.git_clone_config as
                { review_publication?: { required?: boolean } } | undefined
            )?.review_publication?.required
              ? html`<review-cost .flowId=${this.flowId || ''}></review-cost>`
              : nothing
          }
          ${
            this.flow.execution_stats !== null
              ? html`<flow-ci-health-card
                  .flowId=${this.flowId || ''}
                ></flow-ci-health-card>`
              : nothing
          }
          <!-- Recent executions come before the prompt (#1692): the runs are
               why the page is opened, the prompt is reference. -->
          ${this.renderRecentExecutionsCard(actions)}
          ${this.renderSkippedTriggers()}
          <!-- #1692: the definition follows the runs. -->
          <!-- Flow Info Card -->
          ${this.renderDetailsCard()} ${this.renderPromptCards()}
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
          ${this.renderGovernanceDisclosure()} ${this.renderCheckoutCards()}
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
    Router.go(consoleHref(`/console/flows/executions/${executionId}`));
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
    const cost = this.lifetimeCost;
    const { finished, failed, average, lastSuccess } = this.recentFacts();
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
        ${
          cost === nothing
            ? nothing
            : html`${sep}<span>Lifetime spend ${cost}</span>`
        }
        ${
          finished.length
            ? html`${sep}<span
                  class="strip-sample"
                  data-testid="flow-summary-sample"
                  title=${`From the last ${finished.length} finished runs`}
                  >${Math.round((failed / finished.length) * 100)}% failed in
                  ${finished.length} recent finished
                  run${finished.length === 1 ? '' : 's'}${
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
          href=${consoleHref(
            `/console/flows/executions?flow_id=${encodeURIComponent(
              this.flowId || ''
            )}`
          )}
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
    const generation = this.flowLoadGeneration;
    this.scheduleNever = false;
    if (
      this.flow?.trigger_event_source !== 'schedule' ||
      !this.flow.schedule_config
    ) {
      this.scheduleNextRuns = [];
      return;
    }
    try {
      const preview = await previewFlowSchedule(this.flow.schedule_config);
      if (generation !== this.flowLoadGeneration) return;
      this.scheduleNextRuns = preview.next_run_times.slice(0, 3);
      this.scheduleNever = preview.next_run_times.length === 0;
    } catch (error) {
      if (generation !== this.flowLoadGeneration) return;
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
    const lastRun =
      this.flow.execution_stats === null ? undefined : this.recentExecutions[0];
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
    if (!interactive?.enabled || !this.flowId || this.runsRefused) return;
    try {
      const page = await conversationRequest<FlowConversation[]>(
        `flow-conversations?${new URLSearchParams({ flow_id: this.flowId })}`
      );
      if (generation !== this.flowLoadGeneration || this.runsRefused) return;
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
    if (!this.flow.is_enabled || this.flow.retired_at || this.isCiOnlyReview)
      return;
    const action = this.beginAction('execute_flows');
    if (!action) return;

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
      await this.executeTestRun(action);
    }
  }

  async toggleFlowEnabled(): Promise<void> {
    if (this.flow.retired_at) return;
    const action = this.beginAction('edit_flows');
    if (!action) return;

    try {
      // Toggle the enabled state
      const newEnabledState = !this.flow.is_enabled;

      // Update the flow on the backend; use the response so computed
      // fields (e.g. schedule_state for scheduled flows) stay fresh.
      const updated = await updateFlow(
        action.id,
        {
          is_enabled: newEnabledState,
        },
        { revision: action.revision, noReplay: true }
      );
      if (!action.isCurrent()) return;

      // Update local state
      this.applyConfiguration({
        ...(updated && typeof updated === 'object' ? updated : {}),
        is_enabled: newEnabledState,
      });

      // The switch already moved. Say so where the operator can see it.
      showToast(
        newEnabledState
          ? 'Flow enabled successfully'
          : 'Flow disabled successfully',
        'success'
      );
    } catch (error) {
      if (!action.isCurrent()) return;
      console.error('Failed to toggle flow enabled state:', error);
      const detail = readableError(
        error,
        'Failed to update flow. Please try again.'
      );
      showToast(detail, 'danger');
    } finally {
      if (this.detailAction === action) this.dismissAction();
    }
  }

  private async executeTestRun(
    action: DetailAction,
    triggerEventData?: Record<string, any>
  ) {
    try {
      const { triggerFlowExecution } = await import('../../api');
      if (
        !action.isCurrent() ||
        !this.flow.is_enabled ||
        this.flow.retired_at ||
        this.isCiOnlyReview
      )
        return;
      const execution = await triggerFlowExecution(
        action.id,
        triggerEventData,
        { isCurrent: action.isCurrent, noReplay: true }
      );
      if (!action.isCurrent()) return;
      // Navigate to execution view
      window.location.href = consoleHref(
        `/console/flows/executions/${execution.id}`
      );
    } catch (error) {
      if (!action.isCurrent()) return;
      console.error('Failed to trigger flow execution:', error);
      // The server says why (a read-only review flow names its CI route).
      showToast(
        readableError(error, 'Could not start the run. Try again.'),
        'danger'
      );
    } finally {
      if (this.detailAction === action) this.dismissAction();
    }
  }

  private async submitTestRun() {
    const action = this.detailAction;
    if (
      !this.showTestRunModal ||
      action?.grant !== 'execute_flows' ||
      !this.actionProfileReady()
    )
      return;
    if (!action.isCurrent()) {
      this.cancelTestRun();
      return;
    }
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
    await this.executeTestRun(action, triggerEventData);
  }

  private cancelTestRun() {
    if (this.showTestRunModal) this.dismissAction();
  }

  private updatePlaceholderValue(placeholder: string, value: string) {
    if (!this.showTestRunModal) return;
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
    const wizard =
      this.shadowRoot?.querySelector<FlowCreation>('flow-creation');
    if (wizard && !(await wizard.confirmLeave())) return commands.prevent();
    const form =
      this.shadowRoot?.querySelector<PreloopFlowForm>('preloop-flow-form');
    if (form && !(await form.confirmLeave())) return commands.prevent();
  }

  /** A submit can arrive before Lit removes the old controls. */
  private canSubmitForm(): boolean {
    if (!this.flowLogin || this.flowLogin !== getConsoleReaderIdentity()) {
      this.discardFlow();
      return false;
    }
    return (this.isNew || this.isEditing) && this.canWriteFlow();
  }

  /** Renew an expired profile once, then submit only what is still allowed. */
  private async submitAfterRenewal(
    event: CustomEvent,
    form: EditorForm,
    current: () => boolean
  ): Promise<void | false> {
    const revision = this.flow.revision;
    const refused = await this.renewProfile();
    if (!current() || this.editSaving) return false;
    if (refused) {
      form.formError = refused;
      return false;
    }
    if (revision !== this.flow.revision || !this.canSubmitForm()) return false;
    return this.saveFlowFromForm(event, form);
  }

  /** Check the live reader even when Lit has not removed the old control yet. */
  private canWriteFlow(): boolean {
    const profile = currentUserProfile();
    const read = this.verificationRead;
    const session = currentConsoleSession();
    return (
      this.isConnected &&
      !!profile &&
      !!this.flowLogin &&
      this.flowLogin === getConsoleReaderIdentity() &&
      this.flowReady &&
      this.permissionsKnown &&
      !this.loadError &&
      !!read?.reader &&
      read.cache === session?.cache &&
      !read.cache?.disposed &&
      read.id === this.flowId &&
      hasConsoleIdentity(profile) &&
      matchesConsoleReader(profile) &&
      this.sameFlowReader(read.reader, profile) &&
      this.sameDraftAccess(read.reader, profile) &&
      (this.isNew
        ? this.canCreateFlows &&
          hasPermission(session?.permissions, 'create_flows') &&
          hasPermission(profile.permissions, 'create_flows')
        : this.canEditFlows &&
          (!this.isEditing || !this.flow.retired_at) &&
          read.confirmed &&
          this.flow.id === read.id &&
          (!this.flow.account_id ||
            this.flow.account_id === profile.account_id) &&
          hasPermission(session?.permissions, 'view_flows') &&
          hasPermission(session?.permissions, 'edit_flows') &&
          hasPermission(profile.permissions, 'view_flows') &&
          hasPermission(profile.permissions, 'edit_flows'))
    );
  }

  renderForm() {
    // Review rerenders the parent. Let the mounted editor keep its working
    // copy until a new flow is loaded, including when returning with Back.
    const editable = this.consolePage && !this.isNew;
    const instance = this._formInstanceId;
    const current = (event: Event) =>
      this.isConnected &&
      !this.checkingDraft &&
      !this.costScope?.disposed &&
      instance === this._formInstanceId &&
      event.target === this.renderRoot.querySelector('preloop-flow-form');
    return repeat(
      this.flowReady ? [instance] : [],
      (instanceId) => instanceId,
      () => html`
        <preloop-flow-form
          .flow=${guard([this.flow], () => this.flow)}
          .reviewChanges=${editable}
          submitLabel=${editable ? 'Continue' : ''}
          .loadFlows=${this.loadEditorFlows}
          .prefetchedAgents=${this.agentsLoaded ? this.longRunningAgents : null}
          @flow-submit=${(e: CustomEvent) => {
            // Hand the save back so the form's button stays busy until the
            // request settles; a double click must not create two flows.
            if (!current(e) || this.editSaving) return;
            const form = e.target as EditorForm;
            if (currentUserProfile()) {
              if (this.canSubmitForm())
                e.detail.waitUntil?.(this.saveFlowFromForm(e, form));
              return;
            }
            const mounted = () =>
              form.isConnected &&
              !this.checkingDraft &&
              !this.costScope?.disposed &&
              instance === this._formInstanceId;
            e.detail.waitUntil?.(this.submitAfterRenewal(e, form, mounted));
          }}
          @flow-reload=${(e: Event) => current(e) && this.loadFlowData()}
          @flow-cancel=${(e: Event) =>
            current(e) &&
            Router.go(
              this.isNew ? '/console/flows' : `/console/flows/${this.flowId}`
            )}
        ></preloop-flow-form>
      `
    );
  }

  private async saveFlowFromForm(
    e: CustomEvent,
    // Once dispatch ends, a target inside this shadow root is cleared.
    form = e.target as EditorForm | null
  ): Promise<void> {
    if (this.checkingDraft || this.costScope?.disposed) return;
    if (this.consolePage && !this.isNew) {
      // New console: fields, then a review of what the save changes, then
      // the save itself (renderConsoleEdit). The form stays mounted, so
      // Back returns to the same draft.
      this.reviewEdit(e);
      return;
    }
    if (this.editSaving) return;
    const generation = this.flowLoadGeneration;
    const current = () =>
      generation === this.flowLoadGeneration &&
      this.flowLogin === getConsoleReaderIdentity();
    this.editSaving = true;
    const payload = e.detail.flow;
    try {
      if (this.isNew) {
        if (this.sourcePresetId) {
          payload.source_preset_id = this.sourcePresetId;
          payload.prompt_customized = false;
          payload.tools_customized = false;
          payload.preset_update_available = false;
        }
        const newFlow = await createFlow(payload);
        if (!current()) return;
        if (e.detail.markSaved) e.detail.markSaved();
        Router.go(`/console/flows/${newFlow.id}`);
      } else {
        // Send the revision the form was loaded with, so a change someone
        // else saved meanwhile is reported instead of overwritten.
        await updateFlow(this.flowId!, payload, {
          revision: this.flow?.revision,
          noReplay: true,
        });
        if (!current()) return;
        if (e.detail.markSaved) e.detail.markSaved();
        Router.go(`/console/flows/${this.flowId}`);
      }
    } catch (error: any) {
      if (!current()) return;
      if (form) {
        form.revisionConflict = error instanceof FlowRevisionConflictError;
        form.formError =
          error?.message || 'Failed to save flow. Please try again.';
      }
    } finally {
      if (generation === this.flowLoadGeneration) this.editSaving = false;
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
      'max_total_tokens',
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
    if (project) return project.name || projectId;
    return this._loadingReferenceData ? 'Loading…' : 'Unavailable project';
  }

  /** The name of the one runner this flow is pinned to by id, once read. */
  @state() private pinnedRunner = '';

  private async loadPinnedRunner(generation: number): Promise<void> {
    this.pinnedRunner = '';
    const pool = this.flow.runner_pool;
    if (!isUuid(pool)) return;
    try {
      const runner = (await getRunners()).find((item) => item.id === pool);
      if (generation === this.flowLoadGeneration)
        this.pinnedRunner = runner?.name ?? '';
    } catch {
      // The page then says "a private runner", which is still true.
    }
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
}
