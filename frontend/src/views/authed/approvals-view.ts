import { visibleLine, visibleText } from '../../utils/visible-text';
import { calledTool, callLabel } from '../../utils/tool-label';
import { changedLine } from '../../components/argument-changes';
import '../../components/conversation-activity';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import { consoleHref } from '../../console-route-aliases';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import { argumentInspection } from '../../utils/argument-language';
import { approvalRuleAction } from '../../utils/approval-question';
import { testedArguments } from '../../utils/rule-words';
import { approvalDecisionCause } from '../../utils/approvals';
import { hasExternalDecision } from '../../actions/approval-actions';
import { DecisionKeys } from '../../utils/decision-keys';
import { letterKeysOn, saveLetterKeys } from '../../console-inbox-bulk';
import { holdApproval, undoHeld } from '../../approval-hold';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '../../components/approval-request-content';
import { visibleApprovalArguments } from '../../utils/approval-identity';
import { deliveryFailureText } from '../../services/chat-api';
import { REST_API_PREFIX } from '../../api-path';
import { formatCount, formatCountExact } from '../../utils/count-format';
import { ConsoleStatus } from '../../controllers/console-status';
import {
  approvalStatusParam,
  replaceListFilters,
} from '../../utils/list-filter-url';
import { html, css, nothing, unsafeCSS } from 'lit';
import {
  unifiedInboxChosen,
  unifiedInboxKnownOff,
} from '../../console-inbox-item';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { LOCATION_CHANGED, Router } from '../../router';
import { isNewConsole } from '../../utils/console-preferences';
import {
  AuthedElement,
  fetchWithAuth,
  approveRequest,
  declineRequest,
  decideApprovalsBatch,
  listRunnerFlowGrants,
  revokeRunnerFlowGrant,
  type RunnerFlowGrant,
} from '../../api';
import type { ApprovalRequest } from '../../types';
import '../../components/question-answer-panel';
import type { QuestionAnswerDetail } from '../../components/question-answer-panel';
import { questionFormSummary } from '../../utils/question-form';
import {
  formatFutureRelativeTime,
  formatRelativeTime,
  parseUTCDate,
} from '../../utils/date';
import { approvalRequesterName } from '../../utils/approval-identity';
import '../../components/repository-chip';
import {
  APPROVAL_REQUESTS_PAGE_LIMIT,
  approvalStateLabel,
  approvalStateVariant,
  pendingDeclineMessage,
  approvalStatusVariant,
  callerStoppedWaiting,
  liveRuleContext,
  decisionOutcome,
  isResolvedStatus,
  isExpiringSoon,
  isUnexpiredPendingRequest,
  normalizeApprovalRequest,
  partitionApprovalRequests,
} from '../../utils/approvals';
import {
  approvalActions,
  approvalDetailUrl,
  denyConfirmation,
  isApprovalQuestion,
  isDecidableRequest,
  hasChangedArguments,
  requestNeedsForm,
} from '../../actions/approval-actions';
import { intersectActions, offersAction } from '../../actions/registry';
import type { ResourceAction } from '../../components/resource-actions';
import { confirmWithReason, showToast } from '../../components/confirm-dialog';
import {
  ListSelectionController,
  confirmBulkAction,
  formatItemNames,
  type BulkAction,
  type BulkItem,
  type BulkResult,
} from '../../components/list-selection';
import '../../components/list-selection';
import '../../components/list-bar-swap';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import '../../components/approval-rule-context-block';
import '../../components/runner-flow-approval-context';
import '../../components/attribution-line';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/tag/tag.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import { debugLog } from '../../utils/debug';
import '../../components/view-header';
import '../../components/policy-proposals';
import '../../table/table-pagination';

/**
 * Ids the operator has already had on screen, so a request that arrived since
 * the last visit can carry a "new" dot. Client-side on purpose: the record has
 * no `viewed_at` column, and a per-browser memory is honest about that.
 */
const SEEN_STORAGE_KEY = 'preloop.approvals.seen';

/** Cap on the stored seen set, so the key cannot grow without bound. */
const SEEN_STORAGE_LIMIT = 500;

interface ApprovalStats {
  total: number;
  approved: number;
  declined: number;
  expired: number;
  cancelled: number;
  avgResponseTimeMinutes: number;
  /** Percentage of HUMAN decisions that were approvals. Excludes bypassed/AI. */
  approvalRate: number;
  /** Approvals and declines a person made (not a bypass, not AI). */
  humanApproved: number;
  humanDeclined: number;
  /** Requests auto-approved by a recorded setting or policy, with no human review. */
  autoApprovedByBypass: number;
}

/** History rows per page. Cards are tall; 25 keeps a page short. */
export const HISTORY_PAGE_SIZE = 25;

/** `GET /approval-requests/stats`: counts over the whole account. */
interface ApprovalStatsResponse {
  total: number;
  pending: number;
  approved: number;
  declined: number;
  expired: number;
  cancelled: number;
  human_approved: number;
  human_declined: number;
  auto_approved_by_bypass: number;
  avg_response_minutes: number | null;
  tools: string[];
  has_native_delivery_warning?: boolean;
  chat_delivery_failures?: Array<{
    provider: string;
    count: number;
    since: string;
    reason: string;
  }>;
}

function isStatsResponse(value: unknown): value is ApprovalStatsResponse {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value) &&
    typeof (value as ApprovalStatsResponse).total === 'number'
  );
}

function byNewest(a: ApprovalRequest, b: ApprovalRequest): number {
  return (
    parseUTCDate(b.requested_at).getTime() -
    parseUTCDate(a.requested_at).getTime()
  );
}

@customElement('approvals-view')
export class ApprovalsView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private approvalRequests: ApprovalRequest[] = [];

  @state()
  private filteredRequests: ApprovalRequest[] = [];

  /** Pending, not expired: the requests an operator can still decide. */
  @state()
  private waitingRequests: ApprovalRequest[] = [];

  /** Everything already decided, expired or cancelled. */
  @state()
  private historyRequests: ApprovalRequest[] = [];

  @state() private previewId = '';
  /** Id of the request whose row decision is in flight, if any. */
  @state()
  private decidingId: string | null = null;

  @state()
  private loading = true;

  /**
   * True when a page came back full and the server stated no total, so more
   * rows may exist. Drives the honest "last N" label on the stat strip.
   */
  @state()
  private hasMore = false;

  @state()
  private stats: ApprovalStats = {
    total: 0,
    approved: 0,
    declined: 0,
    expired: 0,
    cancelled: 0,
    avgResponseTimeMinutes: 0,
    approvalRate: 0,
    humanApproved: 0,
    humanDeclined: 0,
    autoApprovedByBypass: 0,
  };

  /**
   * Status shown when the URL names none. Pending: what needs a person is
   * the reason to open the page; the history is one select away and paged
   * on the server instead of loaded whole.
   */
  static readonly DEFAULT_STATUS = 'pending';

  @state()
  private statusFilter: string = ApprovalsView.DEFAULT_STATUS;

  /** 0-based page of the history, paged on the server. */
  @state()
  private historyPage = 0;

  @state()
  private historyPageSize = HISTORY_PAGE_SIZE;

  /** Rows the history filter matches on the server; null when not stated. */
  @state()
  private historyTotal: number | null = null;

  /** Rows on the current history page, for the pager's range. */
  @state()
  private historyPageRows = 0;

  /** Account-wide counts from the server; null until (or unless) loaded. */
  @state()
  private serverStats: ApprovalStatsResponse | null = null;

  /** Bumped per list load; a slower, older response is dropped. */
  private loadSeq = 0;
  private refreshTimer?: number;
  private loadController?: AbortController;
  private statsController?: AbortController;

  @state()
  private toolFilter: string = 'all';

  @state()
  private searchQuery: string = '';

  /** Id of the question currently being answered, if any. */
  @state()
  private answeringId: string | null = null;

  @state()
  private answerError: string | null = null;

  /**
   * Why the list could not be loaded, if it could not. An outage must never
   * read as "nothing is waiting", so while this is set the empty state is not
   * shown.
   */
  @state()
  private loadError: string | null = null;

  /**
   * Ticks once a second while anything in "Waiting for you" can still expire,
   * so a request that times out with the list open leaves that group and
   * loses its Approve/Deny buttons instead of offering a dead decision.
   */
  @state()
  private nowMs = Date.now();

  /**
   * Which request the keyboard is on, by id. Null means the keyboard has not
   * been used yet (so no row steals the tab stop), or the request it was on
   * has left the list.
   *
   * Tracked by id and not by position: live updates insert, re-sort and drop
   * rows, and a position would then point at a different request, so A would
   * approve a tool call the operator never read.
   */
  @state()
  private focusedId: string | null = null;

  /** Position of the focused request in `navigableRequests`, or -1. */
  private get focusedIndex(): number {
    if (!this.focusedId) return -1;
    return this.navigableRequests.findIndex(
      (request) => request.id === this.focusedId
    );
  }

  /**
   * The shared console selection: the same checkbox, keys and bulk bar every
   * other collection uses (`components/list-selection.ts`). Only rows that
   * can still be decided are handed to it, so the bar can never offer to
   * approve something that has already expired.
   */
  private selection = new ListSelectionController<ApprovalRequest>(this, {
    idOf: (request) => request.id,
    letterKeys: () => this.letterKeys,
  });

  /** Selected ids, in the order they were picked. Read by the tests. */
  get selectedIds(): string[] {
    return [...this.selection.selectedIds];
  }

  /** Waiting rows the operator had not seen when the page loaded. */
  @state()
  private newIds: string[] = [];

  /** True while a deny confirmation is open, so A cannot fire behind it. */
  private confirming = false;

  /** Set when the focused row must be focused after the next render. */
  private pendingFocus = false;
  private decisionKeys = new DecisionKeys(this);
  @state() private letterKeys = letterKeysOn();
  @state() private holding = '';

  private unsubscribe?: () => void;
  private tickTimer?: ReturnType<typeof setInterval>;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      .load-error {
        margin-bottom: var(--sl-spacing-medium);
      }

      .load-error-body {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
        justify-content: space-between;
      }

      /* One hairline strip, not six boxes: these are counts, not cards. */
      .stat-strip {
        display: flex;
        flex-wrap: wrap;
        gap: 0.25rem 0.75rem;
        padding: var(--sl-spacing-small) 0;
        margin-bottom: var(--sl-spacing-medium);
        border-top: 1px solid var(--console-hairline);
        border-bottom: 1px solid var(--console-hairline);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
      }

      .stat-strip strong {
        color: var(--console-body-color);
        font-weight: 600;
      }

      /* A quiet dot, not a hairline: at hairline weight the middot vanishes
         and the strip reads "3 requests 1 waiting". */
      .stat-strip .separator {
        color: var(--console-meta-color);
      }

      .filters-row {
        display: flex;
        gap: var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-large);
        flex-wrap: wrap;
        align-items: flex-end;
      }

      .filters-row sl-select {
        min-width: 150px;
      }

      .filters-row sl-input {
        flex: 1;
        min-width: 200px;
      }

      .approval-list {
        container-type: inline-size;
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .history-pager {
        display: block;
        margin-top: var(--sl-spacing-medium);
      }

      .error {
        color: var(--sl-color-danger-700);
      }

      .approval-item {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        transition: all 0.2s ease;
      }

      /* The keyboard row: a ring for the keyboard, nothing for the pointer. */
      .approval-item:focus-visible {
        outline: 2px solid var(--sl-color-primary-500);
        outline-offset: 2px;
      }

      /* A selected row is marked at its edge, not filled: a row is never
         tinted by its state. */
      .approval-item.selected {
        border-left: 3px solid var(--sl-color-primary-500);
        padding-left: calc(var(--sl-spacing-medium) - 2px);
      }

      /* Meta text, at the meta size and the meta colour: neutral-500 at 12px
         does not hold contrast on a dark card. */
      .key-legend {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-left: auto;
      }

      .new-dot {
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        flex-shrink: 0;
      }

      .approval-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
      }

      /* The select box sits in the same 40px column every console list uses,
         so rows with and without one still line up. */
      .row-select {
        flex: 0 0 auto;
        width: 24px;
      }

      .approval-item.question {
        border-left: 3px solid #30c9e8;
      }

      .answer-error {
        color: var(--sl-color-danger-600);
        font-size: var(--sl-font-size-small);
      }

      /* A row cannot hold a form, so it states the size of the job and links
         to the page that can. */
      .form-summary {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 0.5rem;
        font-size: var(--console-text-meta, 13px);
        color: var(--sl-color-neutral-600);
        padding: 0.5rem 0 0 0;
      }

      .form-summary sl-icon {
        color: var(--console-meta-color);
      }

      .approval-item:hover {
        border-color: var(--sl-color-primary-300);
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.05);
      }

      .approval-item.pending {
        border-left: 3px solid var(--sl-color-warning-500);
      }

      .approval-item.approved {
        border-left: 3px solid var(--sl-color-success-500);
      }

      .approval-item.declined {
        border-left: 3px solid var(--sl-color-danger-500);
      }

      .approval-item.expired {
        border-left: 3px solid var(--sl-color-neutral-400);
      }

      .approval-item.cancelled {
        border-left: 3px solid var(--sl-color-neutral-400);
      }

      .approval-info .reason {
        white-space: pre-wrap;
      }
      summary.arguments {
        cursor: pointer;
        color: var(--console-link-color);
      }
      .approval-info {
        overflow-wrap: anywhere;
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        flex: 1;
        min-width: 0;
      }

      .approval-tool {
        flex-wrap: wrap;
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
      }

      .approval-tool > *,
      .approval-meta > *,
      .approval-info sl-badge::part(base) {
        max-width: 100%;
        box-sizing: border-box;
      }

      .approval-info sl-badge::part(base) {
        white-space: normal;
        text-align: start;
      }

      .approval-header-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }
      .request-title {
        font-weight: 500;
      }

      .approval-tool code {
        font-family: monospace;
        background: var(--sl-color-neutral-100);
        padding: 0.125rem 0.375rem;
        border-radius: var(--sl-border-radius-small);
        font-size: var(--sl-font-size-small);
      }

      .tested-args {
        gap: var(--sl-spacing-small);
      }
      .tested-name {
        color: var(--console-meta-color);
        margin-right: var(--sl-spacing-2x-small);
      }
      .approval-meta {
        display: flex;
        gap: var(--sl-spacing-medium);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
        flex-wrap: wrap;
      }

      /* The attribution sits with the meta lines, not above them. */
      .row-attribution {
        margin-top: 2px;
      }

      .approval-meta-item {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-2x-small);
      }

      .approval-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        justify-content: flex-end;
      }

      /* Destructive last, after a large gap, never beside the everyday action. */
      .approval-actions .row-deny {
        margin-left: var(--sl-spacing-large);
      }

      .approval-actions .row-details {
        color: var(--sl-color-primary-600);
        font-size: var(--sl-font-size-small);
        text-decoration: none;
        margin-left: var(--sl-spacing-small);
      }

      .approval-actions .row-details:hover {
        text-decoration: underline;
      }

      /* A sidebar can leave a narrow list even on a wide viewport. */
      @container (max-width: 38rem) {
        .approval-row {
          display: grid;
          grid-template-columns: auto minmax(0, 1fr);
          column-gap: var(--sl-spacing-small);
          align-items: start;
        }

        .approval-info,
        .approval-actions {
          grid-column: 1 / -1;
        }

        .row-select + .approval-info {
          grid-column: 2;
        }

        .approval-actions {
          row-gap: var(--sl-spacing-large);
        }

        .approval-actions sl-button::part(base),
        .approval-actions .row-details {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }

      .approval-group {
        margin-bottom: var(--sl-spacing-large);
      }

      .group-header {
        flex-wrap: wrap;
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .group-header h2 {
        margin: 0;
        font-size: var(--sl-font-size-medium);
        font-weight: 600;
      }

      .summary-row {
        display: flex;
        gap: var(--sl-spacing-large);
        margin-bottom: var(--sl-spacing-large);
      }

      .summary-card {
        flex: 1;
      }

      .response-time-breakdown {
        display: flex;
        gap: var(--sl-spacing-large);
        margin-top: var(--sl-spacing-medium);
      }

      .response-time-item {
        text-align: center;
      }

      .response-time-value {
        font-size: 1.5rem;
        font-weight: 600;
        color: var(--sl-color-primary-600);
      }

      .response-time-label {
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }
    `,
  ];

  /** Bound once so the host listener can be removed on disconnect. */
  private readonly onKeyDown = (event: KeyboardEvent) =>
    this.handleKeyDown(event);

  /** True once the new console hands this address to the unified Inbox. */
  @state() private unified = false;
  @state() private choosing = false;

  onAfterEnter(): void {
    this.requestUpdate();
  }

  async connectedCallback() {
    super.connectedCallback();
    if (!unifiedInboxKnownOff()) {
      // Cold load in the new frame: wait for the frame before any read.
      this.choosing = true;
      const unified = await unifiedInboxChosen();
      if (!this.isConnected) return;
      // A private decision link has its own reader and no Inbox dependency.
      if (
        unified &&
        !new URLSearchParams(location.search).has('conversation_id')
      ) {
        await consoleRouteLoaders['inbox-view']();
        if (!this.isConnected) return;
      }
      this.choosing = false;
      this.unified = unified;
      if (unified) return;
    }
    this.readFilterLocation();
    window.addEventListener('popstate', this.onFilterNavigation);
    window.addEventListener(LOCATION_CHANGED, this.onFilterNavigation);
    window.addEventListener('keydown', this.onKeyDown);
    void this.loadFlowGrants();
    this.connectWebSocket();
    this.refreshTimer = window.setInterval(() => {
      if (!document.hidden && !this.loadController)
        void this.loadApprovalRequests();
    }, 15000);
    await this.loadApprovalRequests();
  }

  /** Standing "always allow this flow on this runner" grants of this owner. */
  @state() private flowGrants: RunnerFlowGrant[] = [];

  private async loadFlowGrants(): Promise<void> {
    const grants = await listRunnerFlowGrants().catch(
      () => [] as RunnerFlowGrant[]
    );
    this.flowGrants = Array.isArray(grants) ? grants : [];
  }

  private async revokeFlowGrant(grant: RunnerFlowGrant): Promise<void> {
    try {
      await revokeRunnerFlowGrant(grant.id);
      this.flowGrants = this.flowGrants.filter((row) => row.id !== grant.id);
      showToast('Grant revoked. Later runs of the flow ask again.', 'neutral');
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : String(error),
        'danger'
      );
    }
  }

  private renderFlowGrants() {
    if (!this.flowGrants.length) return nothing;
    return html`<section class="flow-grants" aria-label="Always allowed flows">
      <h3>Always allowed on your runners</h3>
      <ul>
        ${this.flowGrants.map(
          (grant) =>
            html`<li>
              <span
                >${grant.flow_name || 'A flow'} on
                ${grant.runner_name || 'a runner'}</span
              >
              <sl-button
                class="revoke-flow-grant"
                size="small"
                variant="text"
                @click=${() => void this.revokeFlowGrant(grant)}
                >Revoke</sl-button
              >
            </li>`
        )}
      </ul>
    </section>`;
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    window.clearInterval(this.refreshTimer);
    ++this.loadSeq;
    this.loadController?.abort();
    this.statsController?.abort();
    if (this.statsTimer !== null) window.clearTimeout(this.statsTimer);
    this.statsTimer = null;
    if (this.causeRefreshTimer !== null)
      window.clearTimeout(this.causeRefreshTimer);
    this.causeRefreshTimer = null;
    window.removeEventListener('popstate', this.onFilterNavigation);
    window.removeEventListener(LOCATION_CHANGED, this.onFilterNavigation);
    if (this.filterSearchTimer !== null)
      window.clearTimeout(this.filterSearchTimer);
    window.removeEventListener('keydown', this.onKeyDown);
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.stopTicking();
  }

  private startTicking() {
    if (!this.isConnected || this.tickTimer) return;
    this.tickTimer = setInterval(() => {
      this.nowMs = Date.now();
      this.applyFilters();
    }, 1000);
  }

  private stopTicking() {
    if (this.tickTimer) {
      clearInterval(this.tickTimer);
      this.tickTimer = undefined;
    }
  }

  /** Tick only while a waiting row still has an expiry that can pass. */
  private syncExpiryTick() {
    if (this.waitingRequests.some((request) => request.expires_at)) {
      this.startTicking();
    } else {
      this.stopTicking();
    }
  }

  /** Waiting rows first, then history: the order the keyboard walks. */
  private get navigableRequests(): ApprovalRequest[] {
    return [...this.waitingRequests, ...this.historyRequests];
  }

  /**
   * The rows a bulk decision can touch: waiting, not a question, and not a
   * form.
   *
   * A question is answered, not approved in bulk. A form-bearing
   * `request_approval` is the same: the decision is the filled-in form, and
   * the per-row checkbox already refuses it. Selecting it here would only
   * strip Approve from the bulk bar and let bulk Deny deny the form as a
   * side effect. A call that an approver changed is read on its own page first.
   * Anything already resolved or timed out has nothing left to
   * decide. Handing only these to the controller means a row that expires
   * while the page is open drops out of the selection by itself.
   */
  private get selectableRequests(): ApprovalRequest[] {
    return this.waitingRequests.filter(
      (request) =>
        isDecidableRequest(request, this.nowMs) &&
        !request.require_reason &&
        !requestNeedsForm(request) &&
        !hasChangedArguments(request)
    );
  }

  /** Ids of requests this browser has already shown, oldest dropped first. */
  private readSeenIds(): string[] {
    try {
      const raw = window.localStorage.getItem(SEEN_STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed)
        ? parsed.filter((id): id is string => typeof id === 'string')
        : [];
    } catch {
      return [];
    }
  }

  private writeSeenIds(ids: string[]) {
    try {
      window.localStorage.setItem(
        SEEN_STORAGE_KEY,
        JSON.stringify(ids.slice(-SEEN_STORAGE_LIMIT))
      );
    } catch {
      // A blocked or full storage only costs the dot, never the list.
    }
  }

  /**
   * Mark which waiting rows arrived since the last visit, then record every
   * waiting row as seen so the dot clears on the next load.
   */
  private markNewSinceLastVisit() {
    const seen = new Set(this.readSeenIds());
    const waitingIds = this.waitingRequests.map((request) => request.id);
    this.newIds = waitingIds.filter((id) => !seen.has(id));
    if (this.newIds.length === 0) return;
    this.writeSeenIds([...seen, ...this.newIds]);
  }

  /**
   * J and K can start from the page. A and D require the exact row a
   * person deliberately focused, even when a refresh reuses its DOM node.
   *
   * X, shift+X and Escape are not here: selection keys belong to the shared
   * `ListSelectionController`, which every other console collection installs,
   * and which finds the row from the event path (J and K have already put the
   * focus there).
   */
  private handleKeyDown(event: KeyboardEvent) {
    if (this.confirming || this.decisionKeys.blocked(event)) return;
    const path = event.composedPath();
    if (
      !path.includes(this) &&
      path[0] !== document.body &&
      path[0] !== document
    )
      return;
    if (event.key.length === 1 && (!this.letterKeys || !letterKeysOn())) return;
    const interactive = path.some((node) => {
      const tag = (node as HTMLElement)?.tagName?.toLowerCase();
      return (
        tag === 'input' ||
        tag === 'textarea' ||
        tag === 'sl-input' ||
        tag === 'sl-textarea' ||
        tag === 'sl-select' ||
        tag === 'button' ||
        tag === 'a' ||
        tag === 'sl-button' ||
        tag === 'sl-menu-item' ||
        tag === 'sl-icon-button' ||
        (node as HTMLElement)?.isContentEditable === true
      );
    });
    if (interactive) return;

    const requests = this.navigableRequests;
    if (requests.length === 0) return;
    const key = event.key;

    if (key === 'j' || key === 'J' || key === 'ArrowDown') {
      event.preventDefault();
      this.moveFocus(1);
      return;
    }
    if (key === 'k' || key === 'K' || key === 'ArrowUp') {
      event.preventDefault();
      this.moveFocus(-1);
      return;
    }

    // Looked up by id: if the request the operator was reading has gone,
    // nothing happens rather than a neighbour being opened.
    const focused = requests.find((request) => request.id === this.focusedId);
    if (!focused) return;

    if (key.toLowerCase() === 'a' || key.toLowerCase() === 'd') {
      if (
        this.decidingId ||
        this.selection.busy ||
        !this.decisionKeys.take(event, focused.id)
      )
        return;
      const approve = key.toLowerCase() === 'a';
      const action = this.requestActions(focused).find(
        (item) => item.id === (approve ? 'approve' : 'deny')
      );
      if (action && !action.disabled) {
        if (approve) void this.handleRowApprove(focused, true);
        else action.onClick?.();
      } else if (approve && !action && focused.status === 'pending') {
        Router.go(approvalDetailUrl(focused));
      }
      return;
    }
    if (key === 'Enter' && path.includes(this)) {
      event.preventDefault();
      Router.go(consoleHref(`/console/approval/${focused.id}`));
      return;
    }
  }

  private moveFocus(delta: number) {
    const requests = this.navigableRequests;
    const last = requests.length - 1;
    const current = this.focusedIndex;
    const next = current < 0 ? 0 : current + delta;
    this.focusedId = requests[Math.min(Math.max(next, 0), last)]?.id ?? null;
    this.pendingFocus = true;
    this.requestUpdate();
  }

  /**
   * Hands the selection the rows the page is about to paint.
   *
   * In `willUpdate` and not in `applyFilters` so that every path that can take
   * a row off the page (a filter change, a decision, the expiry tick, a
   * websocket update) prunes before the bulk bar is built. The bar renders
   * above the rows, so a count pruned later in the pass would paint over a
   * page that no longer has those rows.
   */
  protected willUpdate() {
    this.selection.setItems(this.selectableRequests);
    // A focused request that left the list clears the focus. It never slides
    // onto whichever request now sits at the same position.
    if (this.focusedId && this.focusedIndex < 0) {
      this.decisionKeys.clear();
      this.focusedId = null;
    }
  }

  protected updated() {
    if (!this.pendingFocus) return;
    this.pendingFocus = false;
    if (!this.focusedId) return;
    const row = this.renderRoot.querySelector<HTMLElement>(
      `.approval-item[data-request-id="${CSS.escape(this.focusedId)}"]`
    );
    row?.focus();
    if (row) this.decisionKeys.choose(row, this.focusedId);
  }

  private connectWebSocket() {
    if (!this.isConnected || this.unsubscribe) return;
    this.unsubscribe = unifiedWebSocketManager.subscribe(
      'approvals',
      (message: any) => this.handleWebSocketMessage(message)
    );
  }

  private newApprovalCount = 0;

  private handleWebSocketMessage(message: any) {
    if (!this.isConnected) return;
    debugLog('Approvals view received update:', message);

    // After a failed load the list is incomplete, so patching one row into
    // it would leave the error up over a list that looks half right. A live
    // message means the server is reachable again: re-read the whole list,
    // which clears the error once it succeeds.
    if (
      this.loadError &&
      typeof message?.type === 'string' &&
      message.type.startsWith('approval_')
    ) {
      if (!this.loading) void this.loadApprovalRequests();
      return;
    }

    // Handle new approval request
    if (message.type === 'approval_created') {
      const newApproval: ApprovalRequest = {
        id: message.approval_request_id,
        account_id: message.account_id || '',
        tool_configuration_id: message.tool_configuration_id || '',
        approval_workflow_id: message.approval_workflow_id || '',
        execution_id: message.execution_id || null,
        tool_name: message.tool_name,
        called_name: message.called_name,
        summary: message.summary || null,
        tool_args: message.tool_args || {},
        agent_reasoning: message.agent_reasoning || null,
        managed_agent_name: message.managed_agent_name || null,
        // The broadcast carries the matched-rule snapshot so a live-arriving
        // row explains itself the same way a fetched one does. Null when the
        // approval was raised without rule evaluation.
        rule_context: message.rule_context || null,
        execution_notice: message.execution_notice,
        timeout_decision: message.timeout_decision,
        timeout_approval_notice: message.timeout_approval_notice,
        status: 'pending',
        requested_at: message.requested_at || new Date().toISOString(),
        resolved_at: null,
        expires_at: message.expires_at || null,
        approver_comment: null,
        is_question: message.is_question === true,
        question: message.question || null,
        question_options: message.question_options || [],
        allow_free_text: message.allow_free_text === true,
        // A live-arriving row has to know it carries a form, or it would
        // offer an Approve button the server will refuse.
        question_items: message.question_items || [],
        question_schema: message.question_schema || null,
        has_answer_form: message.has_answer_form === true,
        require_reason: message.require_reason,
      };

      if (!isUnexpiredPendingRequest(newApproval)) {
        return;
      }

      this.newApprovalCount++;
      this.accessibilityStatus.announce(
        `${this.newApprovalCount} new approval ${this.newApprovalCount === 1 ? 'request' : 'requests'}.`
      );
      this.refreshStatsSoon();
      // The server owns the text search; a row it has not matched is not
      // pushed into a searched list, the list is asked again instead.
      // An event too large for the broker arrives without the call's details.
      if (this.searchQuery.trim() || message.details_omitted) {
        void this.loadApprovalRequests();
        return;
      }
      // A shared broadcast omits private addresses. Read the viewer's
      // authorized label using the existing coalesced page refresh.
      if (
        message.rule_context?.requester_user_id ||
        message.require_reason == null
      ) {
        this.refreshDecisionCausesSoon();
      }
      // Add to the beginning of the list
      this.approvalRequests = [
        newApproval,
        ...this.approvalRequests.filter((row) => row.id !== newApproval.id),
      ];
      this.applyFilters();
      this.calculateStats();
    }

    if (message.type === 'approval_updated') {
      this.approvalRequests = this.approvalRequests.map((r) =>
        r.id === message.approval_request_id
          ? {
              ...r,
              execution_notice: message.execution_notice,
              rule_context: liveRuleContext(message, r.rule_context),
            }
          : r
      );
      this.applyFilters();
    }

    // Handle status updates
    if (
      message.type === 'approval_approved' ||
      message.type === 'approval_declined' ||
      message.type === 'approval_expired' ||
      message.type === 'approval_cancelled'
    ) {
      const index = this.approvalRequests.findIndex(
        (r) => r.id === message.approval_request_id
      );
      if (index !== -1) {
        const status = message.type.replace(
          'approval_',
          ''
        ) as ApprovalRequest['status'];
        this.approvalRequests = [
          ...this.approvalRequests.slice(0, index),
          {
            ...this.approvalRequests[index],
            status,
            auto_approved_reason: message.auto_approved_reason,
            execution_notice: message.execution_notice,
            resolved_at: message.resolved_at || new Date().toISOString(),
          },
          ...this.approvalRequests.slice(index + 1),
        ];
        this.applyFilters();
        this.calculateStats();
        if (status === 'approved' || status === 'declined') {
          this.refreshDecisionCausesSoon();
        }
      }
      this.refreshStatsSoon();
    }
  }

  private causeRefreshTimer: number | null = null;

  /** Read a page of evidence without marking individual requests opened. */
  private refreshDecisionCausesSoon(): void {
    if (this.causeRefreshTimer !== null) return;
    this.causeRefreshTimer = window.setTimeout(() => {
      this.causeRefreshTimer = null;
      if (this.isConnected) void this.loadApprovalRequests();
    }, 500);
  }

  private statsTimer: number | null = null;

  /**
   * Re-read the account counts shortly after a decision or a live status
   * change, so the strip moves with the list. Bursts of events cost one
   * request.
   */
  private refreshStatsSoon() {
    if (this.statsTimer !== null) return;
    this.statsTimer = window.setTimeout(() => {
      this.statsTimer = null;
      if (this.isConnected) void this.loadStats();
    }, 500);
  }

  /**
   * One page of the list endpoint and the total it states in
   * `X-Total-Count`. Null when the request failed.
   */
  private async fetchPage(
    params: Record<string, string>,
    signal: AbortSignal
  ): Promise<{
    rows: ApprovalRequest[];
    total: number | null;
  } | null> {
    const query = new URLSearchParams(params).toString();
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/approval-requests?${query}`,
      { signal }
    );
    if (!response.ok) return null;
    const data = await response.json();
    if (!Array.isArray(data)) return null;
    const header = response.headers.get('X-Total-Count');
    const total = header === null || header === '' ? NaN : Number(header);
    return {
      rows: (data as ApprovalRequest[]).map((request) =>
        normalizeApprovalRequest(request)
      ),
      total: Number.isFinite(total) ? total : null,
    };
  }

  /** Tool and text search, which the server applies to both lists. */
  private filterParams(): Record<string, string> {
    const params: Record<string, string> = {};
    if (this.toolFilter !== 'all') params.tool_name = this.toolFilter;
    if (this.searchQuery.trim()) params.q = this.searchQuery.trim();
    return params;
  }

  /** The history query: the status, tool and search filters, one page. */
  private historyParams(): Record<string, string> {
    const params: Record<string, string> = {
      ...this.filterParams(),
      limit: String(this.historyPageSize),
      skip: String(this.historyPage * this.historyPageSize),
    };
    if (this.statusFilter !== 'all') params.status = this.statusFilter;
    return params;
  }

  /** True when the page shows history rows, not only what is waiting. */
  private get showsHistory(): boolean {
    return this.statusFilter !== 'pending';
  }

  /**
   * Load what is waiting (every pending request, up to the endpoint cap) and
   * one server page of the filtered history, then the account-wide stats.
   *
   * The page used to pull the history 100 rows at a time into the browser
   * to filter, search and count it; the server does all three now.
   */
  private async loadApprovalRequests() {
    if (!this.isConnected) return;
    this.loadController?.abort();
    const controller = new AbortController();
    this.loadController = controller;
    const seq = ++this.loadSeq;
    if (!this.approvalRequests.length) this.loading = true;
    this.loadError = null;
    void this.loadStats();
    try {
      const [pending, history] = await Promise.all([
        this.fetchPage(
          {
            ...this.filterParams(),
            status: 'pending',
            // Filtered on the server, so requests this user already voted
            // on cannot fill the page and push out ones still waiting.
            awaiting_me: 'true',
            limit: String(APPROVAL_REQUESTS_PAGE_LIMIT),
          },
          controller.signal
        ),
        this.showsHistory
          ? this.fetchPage(this.historyParams(), controller.signal)
          : Promise.resolve(null),
      ]);
      if (seq !== this.loadSeq) return;
      if (!pending || (this.showsHistory && !history)) {
        this.loadError = "Couldn't load approval requests.";
        return;
      }
      const rows = new Map<string, ApprovalRequest>();
      for (const request of [...pending.rows, ...(history?.rows ?? [])]) {
        rows.set(request.id, request);
      }
      this.approvalRequests = [...rows.values()].sort(byNewest);
      this.historyPageRows = history?.rows.length ?? 0;
      this.historyTotal = history?.total ?? null;
      // Without a stated total, a full page is the only hint that more
      // exist; the strip then says "last N" instead of a total.
      this.hasMore =
        pending.rows.length >= APPROVAL_REQUESTS_PAGE_LIMIT ||
        (history !== null &&
          history.total === null &&
          history.rows.length >= this.historyPageSize);
      this.applyFilters();
      this.markNewSinceLastVisit();
      this.calculateStats();
    } catch (error) {
      if (seq !== this.loadSeq) return;
      console.error('Failed to load approval requests:', error);
      const detail = error instanceof Error ? error.message : '';
      this.loadError = detail
        ? `Couldn't load approval requests. ${detail}`
        : "Couldn't load approval requests.";
    } finally {
      if (seq === this.loadSeq) {
        this.loading = false;
        this.loadController = undefined;
      }
    }
  }

  /** Account-wide counts; the strip falls back to the loaded rows without. */
  private async loadStats(): Promise<void> {
    if (!this.isConnected) return;
    this.statsController?.abort();
    const controller = new AbortController();
    this.statsController = controller;
    const current = () =>
      this.isConnected &&
      !controller.signal.aborted &&
      this.statsController === controller;
    try {
      const response = await fetchWithAuth(
        REST_API_PREFIX + '/approval-requests/stats',
        { signal: controller.signal }
      );
      const data = response.ok ? await response.json() : null;
      if (!current()) return;
      this.serverStats = isStatsResponse(data) ? data : null;
    } catch {
      if (!current()) return;
      this.serverStats = null;
    }
    this.calculateStats();
  }

  /** Move the history to another page (the pager's event). */
  private goToHistoryPage(pageIndex: number) {
    if (pageIndex === this.historyPage || pageIndex < 0) return;
    this.historyPage = pageIndex;
    void this.loadApprovalRequests();
  }

  private setHistoryPageSize(pageSize: number) {
    if (pageSize === this.historyPageSize) return;
    this.historyPageSize = pageSize;
    this.historyPage = 0;
    void this.loadApprovalRequests();
  }

  /** A filter changed: back to the first page, fetched with the new query. */
  private reloadFromFirstPage() {
    this.historyPage = 0;
    void this.loadApprovalRequests();
  }

  /**
   * The default view lists pending requests only, so an empty list there
   * says nothing about the history. The stats total does: "No approval
   * requests yet" over a history of thousands is wrong.
   */
  private get hasApprovalHistory(): boolean {
    return (this.stats?.total || 0) > 0 || (this.historyTotal || 0) > 0;
  }

  private calculateStats() {
    const server = this.serverStats;
    if (server) {
      const decided = server.human_approved + server.human_declined;
      this.stats = {
        total: server.total,
        approved: server.approved,
        declined: server.declined,
        expired: server.expired,
        cancelled: server.cancelled,
        avgResponseTimeMinutes: server.avg_response_minutes ?? 0,
        approvalRate: decided > 0 ? (server.human_approved / decided) * 100 : 0,
        humanApproved: server.human_approved,
        humanDeclined: server.human_declined,
        autoApprovedByBypass: server.auto_approved_by_bypass,
      };
      return;
    }
    const requests = this.approvalRequests;
    const total = requests.length;
    const approved = requests.filter((r) => r.status === 'approved').length;
    const declined = requests.filter((r) => r.status === 'declined').length;
    const expired = requests.filter((r) => r.status === 'expired').length;
    const cancelled = requests.filter((r) => r.status === 'cancelled').length;

    // Calculate average response time for resolved requests
    let totalResponseTime = 0;
    let resolvedCount = 0;
    requests.forEach((r) => {
      if (
        r.resolved_at &&
        (r.status === 'approved' || r.status === 'declined')
      ) {
        const requestTime = parseUTCDate(r.requested_at).getTime();
        const resolvedTime = parseUTCDate(r.resolved_at).getTime();
        totalResponseTime += (resolvedTime - requestTime) / 60000; // minutes
        resolvedCount++;
      }
    });

    const avgResponseTimeMinutes =
      resolvedCount > 0 ? Math.round(totalResponseTime / resolvedCount) : 0;

    // Approval rate counts HUMAN decisions only. Requests auto-approved by a
    // bypass (or decided by AI) never reached a person, so folding them in
    // would overstate how much oversight actually happened - the opposite of
    // what this number is for.
    const humanApproved = requests.filter(
      (r) =>
        r.status === 'approved' && !r.auto_approved_reason && !r.decided_by_ai
    ).length;
    const humanDeclined = requests.filter(
      (r) =>
        r.status === 'declined' && !r.auto_approved_reason && !r.decided_by_ai
    ).length;
    const decidedCount = humanApproved + humanDeclined;
    const approvalRate =
      decidedCount > 0 ? (humanApproved / decidedCount) * 100 : 0;

    // Surfaced separately so an operator can see the unsupervised volume
    // rather than having it silently blended into "approved".
    const autoApprovedByBypass = requests.filter(
      (r) => !!r.auto_approved_reason
    ).length;

    this.stats = {
      total,
      approved,
      declined,
      expired,
      cancelled,
      avgResponseTimeMinutes,
      approvalRate,
      humanApproved,
      humanDeclined,
      autoApprovedByBypass,
    };
  }

  private applyFilters() {
    const now = this.nowMs;
    const normalized = this.approvalRequests.map((request) =>
      normalizeApprovalRequest(request, now)
    );
    if (normalized.some((request, i) => request !== this.approvalRequests[i])) {
      this.approvalRequests = normalized;
      this.calculateStats();
    }

    let filtered = [...this.approvalRequests];

    // Status filter
    if (this.statusFilter === 'decided') {
      filtered = filtered.filter(
        (r) => isResolvedStatus(r.status) || !!r.my_decision
      );
    } else if (this.statusFilter !== 'all') {
      filtered = filtered.filter(
        (r) =>
          r.status === this.statusFilter &&
          // Pending means waiting on you: a request you already voted on
          // stays pending for the other approvers but leaves your queue.
          !(this.statusFilter === 'pending' && r.my_decision)
      );
    }

    // Tool filter
    if (this.toolFilter !== 'all') {
      filtered = filtered.filter((r) => calledTool(r) === this.toolFilter);
    }

    // The text search is the server's (`q`): matching it here again, on a
    // different rendering of the arguments, could drop rows the server
    // counted.

    this.filteredRequests = filtered;

    // What still needs a person comes first, soonest expiry at the top; the
    // rest is history and keeps its newest-first order.
    const { waiting, history } = partitionApprovalRequests(filtered, now);
    this.waitingRequests = waiting;
    this.historyRequests = history;
    this.syncExpiryTick();
  }

  private getUniqueTools(): string[] {
    const tools = new Set(this.approvalRequests.map(calledTool));
    for (const tool of this.serverStats?.tools ?? []) tools.add(tool);
    if (this.toolFilter !== 'all') tools.add(this.toolFilter);
    return Array.from(tools).sort();
  }

  private formatDate(dateStr: string): string {
    return formatRelativeTime(dateStr);
  }

  private formatExpiryDate(dateStr: string): string {
    return formatFutureRelativeTime(dateStr);
  }

  private formatFullDate(dateStr: string): string {
    const date = parseUTCDate(dateStr);
    return date.toLocaleString('en-US', {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  private getStatusVariant(
    status: string
  ): 'primary' | 'success' | 'warning' | 'danger' | 'neutral' {
    return approvalStatusVariant(status);
  }

  private getStatusIcon(status: string): string {
    switch (status) {
      case 'pending':
        return 'hourglass-split';
      case 'approved':
        return 'check-circle';
      case 'declined':
        return 'x-circle';
      case 'expired':
        return 'clock-history';
      case 'cancelled':
        return 'slash-circle';
      default:
        return 'question-circle';
    }
  }

  /** Status values the filter offers; anything else falls back to Pending. */
  static readonly STATUS_VALUES = new Set([
    'all',
    'pending',
    'decided',
    'approved',
    'declined',
    'expired',
    'cancelled',
  ]);

  /**
   * The status from a link. The page labels a declined request "Denied", so
   * `?status=denied` is read as `declined` rather than sent to the server as
   * a value it rejects; an unknown value opens the default view.
   */
  static normalizeStatus(value: string | null): string {
    const status = (value || '').trim().toLowerCase();
    if (status === 'denied') return 'declined';
    return ApprovalsView.STATUS_VALUES.has(status)
      ? status
      : ApprovalsView.DEFAULT_STATUS;
  }

  /** "Show all" from the empty queue: applied in place, like the select. */
  private showAllStatuses = (event: Event): void => {
    event.preventDefault();
    this.statusFilter = 'all';
    this.syncFilterLocation();
    this.applyFilters();
    this.reloadFromFirstPage();
  };

  private filterSearchTimer: number | null = null;
  private readFilterLocation(): void {
    const params = new URLSearchParams(window.location.search);
    this.statusFilter = ApprovalsView.normalizeStatus(
      approvalStatusParam(params)
    );
    this.toolFilter = params.get('tool') ?? 'all';
    this.searchQuery = params.get('q') ?? '';
  }
  private onFilterNavigation = (): void => {
    // A query-only navigation reuses this view. Back may also announce
    // the same filters a second time when the router finishes.
    const { statusFilter, toolFilter, searchQuery } = this;
    this.readFilterLocation();
    if (
      statusFilter === this.statusFilter &&
      toolFilter === this.toolFilter &&
      searchQuery === this.searchQuery
    )
      return;
    this.applyFilters();
    this.reloadFromFirstPage();
  };
  private syncFilterLocation(): void {
    const params = new URLSearchParams(location.search);
    const tabs = ['decided', 'waiting'];
    replaceListFilters({
      // A new choice on the classic page supersedes the original Inbox tab.
      ...(tabs.includes(params.get('state') ?? '') && { state: null }),
      ...(tabs.includes(params.get('tab') ?? '') && { tab: null }),
      // The default is left out of the URL; "all" has to be spelled out.
      status:
        this.statusFilter === ApprovalsView.DEFAULT_STATUS
          ? ''
          : this.statusFilter,
      tool: this.toolFilter === 'all' ? '' : this.toolFilter,
      q: this.searchQuery,
    });
  }

  private handleStatusFilterChange(e: CustomEvent) {
    this.statusFilter = (e.target as HTMLSelectElement).value;
    this.syncFilterLocation();
    this.applyFilters();
    this.reloadFromFirstPage();
  }

  private handleToolFilterChange(e: CustomEvent) {
    this.toolFilter = (e.target as HTMLSelectElement).value;
    this.syncFilterLocation();
    this.applyFilters();
    this.reloadFromFirstPage();
  }

  private handleSearchInput(e: CustomEvent) {
    this.searchQuery = (e.target as HTMLInputElement).value;
    this.syncFilterLocation();
    if (this.filterSearchTimer !== null)
      window.clearTimeout(this.filterSearchTimer);
    this.filterSearchTimer = window.setTimeout(() => {
      this.filterSearchTimer = null;
      this.applyFilters();
      this.reloadFromFirstPage();
    }, 250);
  }

  private isQuestion(request: ApprovalRequest): boolean {
    return isApprovalQuestion(request);
  }

  /**
   * What this row offers, from the shared registry
   * (src/actions/approval-actions.ts). The row, the bulk bar, the keyboard
   * and the request page all read the same predicate, so none of them can
   * offer Approve on a request the others call settled.
   */
  private requestActions(request: ApprovalRequest): ResourceAction[] {
    return approvalActions(request, {
      busy: this.decidingId === request.id || !!this.holding,
      now: this.nowMs,
      onApprove: (target) => void this.handleRowApprove(target),
      onDeny: (target) => void this.handleRowDeny(target),
      includeDetails: true,
    });
  }

  private questionText(request: ApprovalRequest): string {
    return visibleText(
      request.question || request.summary || callLabel(request)
    );
  }

  private applyResolution(
    requestId: string,
    updated: Partial<ApprovalRequest>
  ) {
    const index = this.approvalRequests.findIndex((r) => r.id === requestId);
    if (index === -1) return;
    this.approvalRequests = [
      ...this.approvalRequests.slice(0, index),
      {
        ...this.approvalRequests[index],
        ...updated,
        // Only a final state gets a resolved time: a recorded vote on a
        // request still pending for other approvers is not a resolution.
        resolved_at: isResolvedStatus(
          updated.status ?? this.approvalRequests[index].status
        )
          ? (updated.resolved_at ??
            this.approvalRequests[index].resolved_at ??
            new Date().toISOString())
          : null,
      },
      ...this.approvalRequests.slice(index + 1),
    ];
    this.applyFilters();
    this.calculateStats();
    this.refreshStatsSoon();
  }

  /**
   * Re-read the clock at click time so a row whose expiry passed between
   * ticks cannot still post Approve or Deny.
   */
  private ensureStillWaiting(request: ApprovalRequest): boolean {
    this.nowMs = Date.now();
    if (isDecidableRequest(request, this.nowMs)) return true;
    this.applyFilters();
    return false;
  }

  /**
   * Row-level approve: the same call the detail page makes, taken where the
   * request is seen. Approving is not destructive, so it does not confirm.
   */
  private async handleRowApprove(request: ApprovalRequest, keyboard = false) {
    if (!this.ensureStillWaiting(request)) return;
    this.decidingId = request.id;
    try {
      if (keyboard) {
        const id = 'approval:' + request.id;
        this.holding = request.id;
        const going = await holdApproval([id], request.expires_at);
        this.holding = '';
        const current = this.waitingRequests.find(
          (row) => row.id === request.id
        );
        if (
          !going.has(id) ||
          !current ||
          current.require_reason ||
          hasChangedArguments(current) ||
          requestNeedsForm(current) ||
          current.arguments_version !== request.arguments_version ||
          !this.ensureStillWaiting(current)
        )
          return;
      }
      const updated = await approveRequest(request.id, {
        arguments_version: request.arguments_version,
      });
      const outcome = decisionOutcome('approved', updated);
      this.applyResolution(request.id, outcome);
      showToast(
        outcome.status === 'pending'
          ? `Vote recorded for ${callLabel(request)}. Waiting for the other approvers.`
          : `Approved ${callLabel(request)}.`,
        'success'
      );
    } catch (error: any) {
      showToast(error?.message || 'Failed to approve the request', 'danger');
      console.error('Failed to approve request:', error);
    } finally {
      this.decidingId = null;
    }
  }

  /** Denying stops the agent, so it confirms first (DESIGN.md destructive). */
  private async handleRowDeny(request: ApprovalRequest) {
    if (!this.ensureStillWaiting(request)) return;
    this.confirming = true;
    const comment = await confirmWithReason(
      denyConfirmation({
        tool: request.tool_name,
        agent: request.managed_agent_name,
        // The list does not carry how many approvals a request needs.
      }),
      request.require_reason
    );
    this.confirming = false;
    if (comment === null) return;
    if (!this.ensureStillWaiting(request)) return;
    this.decidingId = request.id;
    try {
      const updated = await declineRequest(request.id, {
        comment: comment || null,
      });
      this.applyResolution(request.id, decisionOutcome('declined', updated));
      showToast(
        updated?.status === 'pending'
          ? pendingDeclineMessage(updated)
          : `Denied ${callLabel(request)}.`,
        'neutral'
      );
    } catch (error: any) {
      showToast(error?.message || 'Failed to deny the request', 'danger');
      console.error('Failed to deny request:', error);
    } finally {
      this.decidingId = null;
    }
  }

  /**
   * The bulk bar offers what every selected request offers, and nothing else:
   * one expired row in the selection takes Approve and Deny off the bar
   * rather than posting a decision the backend refuses.
   *
   * The bar disables its own buttons while a run is in flight, so there is
   * nothing per action to say here.
   */
  private get bulkActions(): BulkAction[] {
    const common = intersectActions(
      this.selection.selectedItems.map((request) =>
        this.requestActions(request)
      )
    );
    return common
      .filter((action) => action.id === 'approve' || action.id === 'deny')
      .map((action) => ({
        id: action.id,
        label: action.label,
        icon: action.icon,
        variant: action.variant as BulkAction['variant'],
      }));
  }

  /** Bulk items carry the tool name, which is what a confirm or toast says. */
  private bulkItems(): Array<BulkItem & { request: ApprovalRequest }> {
    return this.selection.selectedItems.map((request) => ({
      id: request.id,
      name: visibleLine(request.summary?.trim() || callLabel(request)),
      request,
    }));
  }

  private handleBulkAction(event: CustomEvent<{ id: string }>) {
    void this.decideSelection(event.detail.id === 'approve');
  }

  /**
   * Decide every picked row with one call.
   *
   * Both directions confirm. The row buttons do not (approving one request
   * you are looking at is not a leap), but a bulk decision is taken from a
   * count, and the dialog listing the tools is the only place that count is
   * checkable. The server decides each id on its own and reports per id, so a
   * request that expired while the dialog was open costs that row alone and
   * stays selected for a retry.
   */
  private async decideSelection(approved: boolean) {
    const items = this.bulkItems();
    if (items.length === 0) return;

    const noun = items.length === 1 ? 'request' : 'requests';
    this.confirming = true;
    const names = items.map((item) => item.name);
    const comment = approved
      ? undefined
      : await confirmWithReason({
          title: `Deny ${items.length} ${noun}?`,
          message: `These tool calls will not run.\n\n${formatItemNames(names)}`,
          confirmLabel: 'Deny',
          variant: 'danger',
        });
    const confirmed =
      !approved ||
      (await confirmBulkAction({
        title: `Approve ${items.length} ${noun}?`,
        message: 'These tool calls run as soon as you confirm.',
        names,
        confirmLabel: 'Approve',
        variant: 'primary',
      }));
    this.confirming = false;
    if (!confirmed || comment === null) return;

    await this.selection.runBatch(
      approved ? 'approve' : 'deny',
      items,
      async (picked) =>
        this.sendBatchDecision(picked, approved, comment || undefined),
      {
        verb: approved ? 'approve' : 'deny',
        verbPast: approved ? 'approved' : 'denied',
        noun: 'request',
      }
    );
  }

  /** One POST for the whole selection, mapped back to per row outcomes. */
  private async sendBatchDecision<T extends BulkItem>(
    items: readonly T[],
    approved: boolean,
    comment?: string
  ): Promise<BulkResult<T>> {
    const response = await decideApprovalsBatch(
      items.map((item) => item.id),
      approved,
      comment,
      Object.fromEntries(
        this.approvalRequests
          .filter(({ id }) => items.some((item) => item.id === id))
          .map((request) => [request.id, request.arguments_version])
      )
    );
    const byId = new Map(
      (response?.results ?? []).map((result) => [result.id, result])
    );
    const succeeded: T[] = [];
    const failed: Array<{ item: T; message: string }> = [];
    const resolvedAt = new Date().toISOString();
    const expectedStatus = approved ? 'approved' : 'declined';
    for (const item of items) {
      const result = byId.get(item.id);
      const decided =
        result?.ok === true &&
        (result.status == null || result.status === expectedStatus);
      if (decided) {
        succeeded.push(item);
        this.applyResolution(item.id, {
          status: expectedStatus,
          resolved_at: resolvedAt,
        });
        continue;
      }
      if (result?.status === 'expired') {
        this.applyResolution(item.id, {
          status: 'expired',
          resolved_at: resolvedAt,
        });
      }
      failed.push({
        item,
        message: result?.error || 'No result returned',
      });
    }
    // Batch status replies omit attribution. Refresh once for all outcomes,
    // including failures whose current state may differ from the local row.
    if (succeeded.length > 0 || failed.length > 0) {
      this.refreshDecisionCausesSoon();
    }
    return { succeeded, failed };
  }

  /** An answered question is submitted as an approve carrying the answer. */
  private async handleQuestionAnswer(
    request: ApprovalRequest,
    e: CustomEvent<QuestionAnswerDetail>
  ) {
    const { selectedOption, answerText } = e.detail;
    this.answeringId = request.id;
    this.answerError = null;
    try {
      const updated = await approveRequest(request.id, {
        selected_option: selectedOption ?? null,
        answer_text: answerText ?? null,
      });
      this.applyResolution(request.id, {
        ...decisionOutcome('approved', updated),
        approver_comment:
          updated?.approver_comment ?? answerText ?? selectedOption ?? null,
      });
    } catch (error: any) {
      this.answerError = error?.message || 'Failed to send answer';
      console.error('Failed to answer question:', error);
    } finally {
      this.answeringId = null;
    }
  }

  /** Dismissing a question declines it, exactly as the mobile apps do. */
  private async handleQuestionDismiss(request: ApprovalRequest) {
    this.answeringId = request.id;
    this.answerError = null;
    try {
      const updated = await declineRequest(request.id);
      this.applyResolution(request.id, decisionOutcome('declined', updated));
    } catch (error: any) {
      this.answerError = error?.message || 'Failed to dismiss question';
      console.error('Failed to dismiss question:', error);
    } finally {
      this.answeringId = null;
    }
  }

  /** The argument values the matched rule tested, e.g. the operation id. */
  private _renderTestedArguments(request: any) {
    const pairs = testedArguments(
      request.rule_context?.expression,
      request.tool_args
    );
    if (pairs.length === 0) return '';
    return html`<div
      class="approval-meta tested-args"
      data-testid="tested-args"
    >
      ${pairs.map(
        ([path, value]) =>
          html`<span
            ><span class="tested-name">${path}</span>
            <code
              >${value.length > 80 ? `${value.slice(0, 80)}…` : value}</code
            ></span
          >`
      )}
    </div>`;
  }

  render() {
    if (this.unified) {
      // The unified Inbox owns the page's padding and width.
      this.style.padding = '0';
      this.style.maxWidth = 'none';
      const params = new URLSearchParams(location.search);
      if (params.has('conversation_id'))
        return html`<conversation-activity
          section="decisions"
          .conversation=${params.get('conversation_id')}
        ></conversation-activity>`;
      return html`<inbox-view></inbox-view>`;
    }
    if (this.choosing) return nothing;
    if (this.loading) {
      return html`
        <view-header headerText="Approval requests" width="wide"></view-header>
        <div class="loading-container">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
        </div>
      `;
    }

    return html`
      <view-header
        headerText="Approval requests"
        description="Review requests and their outcomes. Approval routes determine who decides each request."
        width="wide"
      >
        <div slot="main-column" class="approval-header-actions">
          ${
            hasPermission(
              currentConsoleSession()?.permissions,
              'view_approvals'
            )
              ? html`<sl-button
                  size="small"
                  href="/console/inbox/approval-routes"
                  >Approval routes</sl-button
                >`
              : nothing
          }
          <sl-dropdown>
            <sl-button slot="trigger" size="small" caret>
              <sl-icon slot="prefix" name="gear"></sl-icon>
              Configure approvals
            </sl-button>
            <sl-menu>
              <!-- The tools view honours ?tab=, so each item lands on the
                 tab it names instead of on whichever one was open last.
                 The destination lives on the item so it can be read. -->
              <sl-menu-item
                data-href=${consoleHref('/console/tools?tab=mcp')}
                @click=${this.openConfigLink}
              >
                <sl-icon slot="prefix" name="tools"></sl-icon>
                MCP tool access rules
              </sl-menu-item>
              <sl-menu-item
                data-href=${consoleHref('/console/tools?tab=native')}
                @click=${this.openConfigLink}
              >
                <sl-icon slot="prefix" name="shield-lock"></sl-icon>
                Native tool approvals (account default)
              </sl-menu-item>
              <sl-menu-item
                data-href="/console/agents"
                @click=${this.openConfigLink}
              >
                <sl-icon slot="prefix" name="robot"></sl-icon>
                Per-agent overrides
              </sl-menu-item>
            </sl-menu>
          </sl-dropdown>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column">
          <policy-proposals></policy-proposals>
          ${this.renderChatDeliveryFailures()}
          ${
            this.serverStats?.has_native_delivery_warning ||
            this.approvalRequests.some(
              (request) =>
                typeof request.tool_args?._preloop_native_delivery_warning ===
                'string'
            )
              ? html`
                  <sl-alert
                    open
                    variant="warning"
                    data-testid="native-delivery-warning"
                  >
                    <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                    A native tool approval had no mobile or chat destination.
                    Email alone may leave an agent waiting. Review pending
                    requests here, configure
                    <a
                      href=${consoleHref('/console/settings/notification-preferences')}
                      >notifications</a
                    >, or run <code>preloop agents pause</code> on the agent's
                    machine to temporarily turn off the local gate.
                  </sl-alert>
                `
              : nothing
          }
          ${this.renderStatStrip()} ${this.renderFlowGrants()}

          <!-- Filters -->
          <div class="filters-row">
            <sl-select
              label="Status"
              value=${this.statusFilter}
              @sl-change=${this.handleStatusFilterChange}
            >
              <sl-option value="all">All statuses</sl-option>
              <sl-option value="pending">Pending</sl-option>
              ${
                isNewConsole() || this.statusFilter === 'decided'
                  ? html`<sl-option value="decided">Decided</sl-option>`
                  : nothing
              }
              <sl-option value="approved">Approved</sl-option>
              <sl-option value="declined">Denied</sl-option>
              <sl-option value="expired">Not answered</sl-option>
              <sl-option value="cancelled">Cancelled</sl-option>
            </sl-select>

            <sl-select
              label="Tool"
              value=${this.toolFilter}
              @sl-change=${this.handleToolFilterChange}
            >
              <sl-option value="all">All tools</sl-option>
              ${this.getUniqueTools().map(
                (tool) =>
                  html`<sl-option value=${tool}
                    >${visibleLine(tool)}</sl-option
                  >`
              )}
            </sl-select>

            <sl-input
              label="Search"
              placeholder="Search by tool, execution ID, or content..."
              clearable
              @sl-input=${this.handleSearchInput}
            >
              <sl-icon name="search" slot="prefix"></sl-icon>
            </sl-input>
          </div>

          <!-- Results count -->
          <div
            class="results-count"
            style="margin-bottom: var(--sl-spacing-medium); color: var(--sl-color-neutral-600); font-size: var(--sl-font-size-small);"
          >
            ${
              this.showsHistory
                ? this.historyTotal !== null
                  ? html`${this.historyTotal.toLocaleString()}
                    ${this.historyTotal === 1 ? 'request matches' : 'requests match'}`
                  : html`Showing ${this.filteredRequests.length} requests`
                : html`${this.waitingRequests.length} waiting in this view`
            }
          </div>

          ${
            this.loadError
              ? html`<sl-alert
                  variant="danger"
                  open
                  class="load-error"
                  data-testid="approvals-load-error"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <div class="load-error-body">
                    <span
                      >${this.loadError} What is waiting for you is unknown
                      until this loads.</span
                    >
                    <sl-button
                      size="small"
                      @click=${() => void this.loadApprovalRequests()}
                      >Retry</sl-button
                    >
                  </div>
                </sl-alert>`
              : nothing
          }

          <!-- Approval Requests List -->
          ${
            this.loadError && this.filteredRequests.length === 0
              ? nothing
              : this.filteredRequests.length === 0
                ? html`
                    <div class="empty-state">
                      <sl-icon name="inbox"></sl-icon>
                      <p>
                        ${
                          this.approvalRequests.length === 0 &&
                          !this.hasApprovalHistory
                            ? 'No approval requests yet. Configure tools to require approval in the Tools section.'
                            : this.showsHistory
                              ? 'No requests match your filters.'
                              : this.approvalRequests.length === 0
                                ? 'Nothing is waiting for a decision.'
                                : 'Nothing is waiting for you. Pick a status to see the history.'
                        }
                      </p>
                      ${
                        this.approvalRequests.length === 0 &&
                        !this.hasApprovalHistory
                          ? html`<sl-button href="/console/tools">
                              <sl-icon slot="prefix" name="gear"></sl-icon>
                              Configure tools
                            </sl-button>`
                          : !this.showsHistory
                            ? html`<sl-button
                                data-testid="show-all-approvals"
                                @click=${this.showAllStatuses}
                              >
                                Show all
                              </sl-button>`
                            : ''
                      }
                    </div>
                  `
                : html`
                    ${this.renderGroup(
                      'Waiting for you',
                      this.waitingRequests,
                      true,
                      0
                    )}
                    ${this.renderGroup(
                      'History',
                      this.historyRequests,
                      false,
                      this.waitingRequests.length
                    )}
                  `
          }
          ${this.renderHistoryPager()}
        </div>
      </div>
    `;
  }

  private renderChatDeliveryFailures() {
    const failures = this.serverStats?.chat_delivery_failures;
    if (!failures?.length) return nothing;
    return html`<sl-alert
      open
      variant="danger"
      data-testid="chat-delivery-failures"
    >
      <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
      ${failures.map(
        ({ provider, count, since, reason }) =>
          html`<div>
            <strong
              >${count} ${count === 1 ? 'approval' : 'approvals'} could not be
              delivered to
              ${provider.charAt(0).toUpperCase() + provider.slice(1)} since
              ${parseUTCDate(since).toLocaleString()}.</strong
            >
            ${deliveryFailureText(reason)}
          </div>`
      )}
      ${failures.length === 1 && failures[0].count === 1 ? 'This request is' : 'These requests are'}
      waiting for a decision.
      <a href=${consoleHref('/console/settings/chat')}
        >Review chat connections</a
      >
    </sl-alert>`;
  }

  /**
   * The shared pager under the history: "26-50 of 40,000 requests", page
   * size, Previous and Next. Hidden while only the waiting group is shown.
   */
  private renderHistoryPager() {
    if (!this.showsHistory || this.loadError) return nothing;
    return html`<table-pagination
      class="history-pager"
      page-index=${this.historyPage}
      page-size=${this.historyPageSize}
      .pageSizes=${[25, 50, 100]}
      .total=${this.historyTotal}
      page-rows=${this.historyPageRows}
      ?has-next=${
        this.historyTotal === null &&
        this.historyPageRows >= this.historyPageSize
      }
      ?loading=${this.loading}
      noun="requests"
      @page-change=${(event: CustomEvent<{ pageIndex: number }>) =>
        this.goToHistoryPage(event.detail.pageIndex)}
      @page-size-change=${(event: CustomEvent<{ pageSize: number }>) =>
        this.setHistoryPageSize(event.detail.pageSize)}
    ></table-pagination>`;
  }

  /**
   * The counts on one hairline strip. The list may only have part of the
   * account's history loaded, so the total is capped to that window: while
   * more pages may exist the strip says "last N" rather than presenting a
   * partial count as the account total.
   */
  private renderStatStrip() {
    const stats = this.stats;
    // The loaded window is the honest ceiling: "Last N" while more may exist,
    // a bare total once a short page proves everything is on screen.
    const loaded = stats.total;
    const capped = !this.serverStats && this.hasMore;
    const avg =
      stats.avgResponseTimeMinutes > 0
        ? stats.avgResponseTimeMinutes < 60
          ? `${stats.avgResponseTimeMinutes}m`
          : `${Math.round(stats.avgResponseTimeMinutes / 60)}h`
        : null;
    // Compact at 1000 and above, exact in the title (DESIGN.md "Numbers").
    const count = (value: number) =>
      html`<strong title=${formatCountExact(value)}
        >${formatCount(value)}</strong
      >`;
    const facts: Array<unknown> = [
      capped
        ? html`Last ${count(loaded)} requests`
        : html`${count(loaded)} requests`,
      html`${count(this.waitingRequests.length)} waiting in this view`,
      html`${count(
        Math.max(0, stats.approved - (stats.autoApprovedByBypass || 0))
      )}
      approved`,
      html`${count(stats.declined)} denied`,
      html`${count(stats.expired)} not answered`,
    ];
    // Auto-approved calls never waited for anyone, so they are not counted
    // under a page about calls that waited for a human decision.
    if ((stats.autoApprovedByBypass || 0) > 0) {
      facts.push(
        html`<span
          title="Allowed by a bypass or an auto-approve rule without waiting for anyone"
          >${count(stats.autoApprovedByBypass)} auto-approved</span
        >`
      );
    }
    if (stats.humanApproved + stats.humanDeclined > 0) {
      // The rate is over human decisions only; say so, so that "100%"
      // next to two timeouts is not read as every request going through.
      // Bypasses and AI decisions are not a person's decision.
      const decided = stats.humanApproved + stats.humanDeclined;
      facts.push(
        html`<span
          title="Share of the requests a person decided that were approved. Timeouts and auto-approvals are not decisions."
          ><strong>${count(stats.humanApproved)} of ${count(decided)}</strong>
          ${decided === 1 ? 'decision' : 'decisions'} by a person approved</span
        >`
      );
    }
    if (avg) {
      facts.push(html`avg response <strong>${avg}</strong>`);
    }
    return html`
      <div class="stat-strip">
        ${facts.map(
          (fact, index) =>
            html`${
                index > 0
                  ? html`<span class="separator" aria-hidden="true">·</span>`
                  : ''
              }<span>${fact}</span>`
        )}
      </div>
    `;
  }

  /**
   * One group of rows under its own heading. "Waiting for you" carries the
   * decision, so it is rendered first and its rows get Approve and Deny.
   */
  private renderGroup(
    title: string,
    requests: ApprovalRequest[],
    waiting: boolean,
    indexOffset: number
  ) {
    if (requests.length === 0) return '';
    const header = html`
      <div class="group-header">
        <h2>${title}</h2>
        <sl-badge pill class="chip" variant=${waiting ? 'warning' : 'neutral'}>
          ${requests.length}
        </sl-badge>
        ${
          waiting
            ? html`<span class="key-legend"
                  >${this.letterKeys ? 'J and K move · X select · A approve or review · D deny with a reason · ' : ''}Enter
                  opens</span
                >
                <sl-switch
                  size="small"
                  ?checked=${this.letterKeys}
                  @sl-change=${(event: Event) => {
                    this.letterKeys = (
                      event.currentTarget as HTMLInputElement
                    ).checked;
                    saveLetterKeys(this.letterKeys);
                  }}
                  >Letter keys</sl-switch
                >`
            : ''
        }
      </div>
    `;
    return html`
      <div class="approval-group">
        ${
          // The waiting group has no filter bar of its own, so its heading is
          // the row the bulk bar takes over: same height, and the rows under
          // it never move when the operator picks one.
          waiting
            ? html`<list-bar-swap ?selecting=${this.selection.count > 0}>
                ${header} ${this.renderBulkBar()}
              </list-bar-swap>`
            : header
        }
        <div
          class="approval-list"
          role="grid"
          aria-multiselectable="true"
          aria-label=${title}
        >
          ${repeat(
            requests,
            (request) => request.id,
            (request, index) =>
              this.renderRequest(request, waiting, indexOffset + index)
          )}
        </div>
      </div>
    `;
  }

  /**
   * Follow the destination the configure menu item carries.
   *
   * Through the router, not `window.location`: these are console pages, and a
   * full page reload would throw away the websocket and reload the shell to
   * reach a sibling view.
   */
  private openConfigLink(event: Event) {
    const href = (event.currentTarget as HTMLElement | null)?.dataset.href;
    if (href) Router.go(href);
  }

  /**
   * The shared bulk bar, docked in the "Waiting for you" heading rather than
   * inserted under it: the heading is this page's toolbar row, and taking it
   * over is what keeps the request rows still when a box is ticked.
   */
  private renderBulkBar() {
    return html`
      <list-bulk-bar
        slot="bulk"
        docked
        label="Approval bulk actions"
        .count=${this.selection.count}
        .total=${this.selection.order.length}
        .actions=${this.bulkActions}
        .running=${this.selection.running}
        @bulk-action=${this.handleBulkAction}
        @selection-select-all=${() => this.selection.toggleAll(true)}
        @selection-clear=${() => this.selection.clear()}
      ></list-bulk-bar>
    `;
  }

  private renderRequest(
    request: ApprovalRequest,
    waiting: boolean,
    index: number
  ) {
    const focused = this.focusedId === request.id;
    const actions = this.requestActions(request);
    const detailsAction = actions.find((action) => action.id === 'details');
    // Only a row that can actually be decided is worth selecting: the bulk
    // bar has nothing to offer for the others.
    const selectable = waiting && offersAction(actions, 'approve');
    const selected = this.selection.isSelected(request.id);
    const context = request.rule_context;
    const args =
      !this.isQuestion(request) &&
      !context?.reference_only &&
      !context?.target &&
      !context?.tool_args_redacted &&
      visibleApprovalArguments(request.tool_args ?? {});
    const isNew = waiting && this.newIds.includes(request.id);
    // Only the case response knows whether this viewer can create or propose.
    const checkCase = isNewConsole() && request.tool_name !== 'owner_consent';
    const ruleAction = this.isQuestion(request)
      ? null
      : checkCase
        ? { href: approvalDetailUrl(request), reason: null }
        : approvalRuleAction(request, 'none');
    return html`
      <div
        class="approval-item ${request.status} ${
          this.isQuestion(request) ? 'question' : ''
        } ${selected ? 'selected' : ''}"
        role="row"
        data-index=${index}
        data-request-id=${request.id}
        data-selection-id=${selectable ? request.id : nothing}
        aria-selected=${selected ? 'true' : 'false'}
        tabindex=${focused || (!this.focusedId && index === 0) ? 0 : -1}
        @focus=${() => {
          this.focusedId = request.id;
        }}
        @click=${(event: MouseEvent) => {
          const row = event.currentTarget as HTMLElement;
          if (
            event.detail === 1 &&
            !event
              .composedPath()
              .some(
                (node) =>
                  node instanceof Element &&
                  node.matches(
                    'a,button,sl-button,details,input,sl-checkbox,list-select-checkbox'
                  )
              )
          )
            this.decisionKeys.choose(row, request.id);
        }}
      >
        <div class="approval-row" role="gridcell">
          ${
            selectable
              ? html`<list-select-checkbox
                  class="row-select"
                  item-id=${request.id}
                  label=${`Select ${visibleLine(request.summary?.trim() || callLabel(request))}`}
                  ?checked=${selected}
                  ?disabled=${this.selection.busy}
                  @selection-toggle=${this.selection.handleToggleEvent}
                ></list-select-checkbox>`
              : ''
          }
          <div class="approval-info">
            <div class="approval-tool">
              ${
                isNew
                  ? html`<span
                      class="new-dot"
                      title="Arrived since your last visit"
                      aria-label="New since your last visit"
                    ></span>`
                  : ''
              }
              <sl-icon
                name=${this.isQuestion(request) ? 'chat-left-quote' : 'tools'}
              ></sl-icon>
              ${
                this.isQuestion(request)
                  ? html`<span
                      class="request-title"
                      title=${this.questionText(request)}
                      >${this.questionText(request)}</span
                    >`
                  : request.summary
                    ? html`<span
                        class="request-title"
                        title=${visibleText(request.summary)}
                        >${visibleText(request.summary)}</span
                      >`
                    : html`<code>${callLabel(request)}</code>`
              }
              <sl-badge
                pill
                class="chip"
                variant=${approvalStateVariant(request)}
              >
                <sl-icon name=${this.getStatusIcon(request.status)}></sl-icon>
                ${
                  request.status === 'pending' &&
                  request.my_decision === 'declined'
                    ? 'Denial recorded'
                    : approvalStateLabel(request)
                }
              </sl-badge>
              <sl-badge pill class="tag-chip" variant="neutral">
                <sl-icon name="cpu"></sl-icon>
                ${approvalRequesterName(request)}
              </sl-badge>
              ${
                ruleAction?.href
                  ? html` <a
                      href=${ruleAction.href}
                      @click=${(event: Event) => event.stopPropagation()}
                    >
                      ${checkCase ? 'View rule options' : 'Create a rule from this call'}
                    </a>`
                  : nothing
              }
              <repository-chip
                wrap
                .toolArgs=${request.tool_args}
              ></repository-chip>
              ${
                ['approved', 'declined'].includes(request.status)
                  ? html`<sl-tooltip
                      content=${approvalDecisionCause(request).description}
                    >
                      <sl-badge
                        pill
                        class="tag-chip"
                        variant="neutral"
                        data-decision-cause
                      >
                        ${approvalDecisionCause(request).label}
                      </sl-badge>
                    </sl-tooltip>`
                  : ''
              }
            </div>
            ${
              hasChangedArguments(request)
                ? html`<small class="changed-line"
                    >${changedLine(request.argument_changes, request.argument_history)}</small
                  >`
                : nothing
            }
            ${ruleAction?.reason ? html`<small>${ruleAction.reason}</small>` : nothing}
            ${
              request.execution_notice
                ? html`<p>${request.execution_notice}</p>`
                : ''
            }
            ${
              request.summary
                ? html`
                    <div class="approval-meta" style="margin-top: 2px;">
                      <span class="approval-meta-item">
                        <code style="font-size: 0.8em;"
                          >${callLabel(request)}</code
                        >
                      </span>
                    </div>
                  `
                : ''
            }
            ${
              request.status === 'expired' && request.chat_delivery_status
                ? html`<div class="approval-meta">
                    ${{ failed: 'Chat delivery failed', late: 'Expired before chat delivery', sent: 'Delivered to chat · No decision before timeout' }[request.chat_delivery_status]}
                  </div>`
                : nothing
            }
            <attribution-line
              wrap
              class="row-attribution"
              .source=${request}
            ></attribution-line>
            ${request.agent_reasoning ? html`<div class="reason"><strong>Why the agent wants this</strong> · ${visibleText(request.agent_reasoning)}</div>` : nothing}
            ${this._renderTestedArguments(request)}
            ${
              args && Object.keys(args).length
                ? html`<details
                    @keydown=${(event: KeyboardEvent) => event.stopPropagation()}
                    @toggle=${(event: Event) => {
                      const details = event.currentTarget as HTMLDetailsElement;
                      this.previewId = details.open
                        ? request.id
                        : this.previewId === request.id
                          ? ''
                          : this.previewId;
                    }}
                    .open=${this.previewId === request.id}
                  >
                    <summary class="arguments">Arguments</summary>
                    ${this.previewId === request.id ? html`<approval-request-content outline .args=${args} .inspection=${argumentInspection(context)}></approval-request-content>` : nothing}
                  </details>`
                : nothing
            }
            ${
              request.rule_context
                ? html`
                    <div class="approval-meta" style="margin-top: 2px;">
                      <approval-rule-context-block
                        compact
                        .ruleContext=${request.rule_context}
                      ></approval-rule-context-block>
                      ${
                        request.rule_context.runner_flow
                          ? html`<runner-flow-approval-context
                              compact
                              .context=${request.rule_context.runner_flow}
                            ></runner-flow-approval-context>`
                          : ''
                      }
                    </div>
                  `
                : ''
            }
            <div class="approval-meta">
              <sl-tooltip content=${this.formatFullDate(request.requested_at)}>
                <span class="approval-meta-item">
                  <sl-icon name="clock"></sl-icon>
                  ${this.formatDate(request.requested_at)}
                </span>
              </sl-tooltip>
              ${
                request.resolved_at
                  ? html`
                      <sl-tooltip
                        content="Resolved: ${this.formatFullDate(
                          request.resolved_at
                        )}"
                      >
                        <span class="approval-meta-item">
                          <sl-icon name="check2-square"></sl-icon>
                          Resolved ${this.formatDate(request.resolved_at)}
                        </span>
                      </sl-tooltip>
                    `
                  : ''
              }
              ${
                // A caller that stopped waiting is not waiting on this
                // window any more, so no countdown is shown for it (#2818).
                request.expires_at && waiting && !callerStoppedWaiting(request)
                  ? html`
                      <sl-tooltip
                        content="Expires: ${this.formatFullDate(
                          request.expires_at
                        )}"
                      >
                        <sl-badge
                          pill
                          class="chip"
                          variant=${
                            isExpiringSoon(request, this.nowMs)
                              ? 'warning'
                              : 'neutral'
                          }
                        >
                          <sl-icon name="hourglass"></sl-icon>
                          expires ${this.formatExpiryDate(request.expires_at)}
                        </sl-badge>
                      </sl-tooltip>
                    `
                  : ''
              }
            </div>
          </div>
          <div class="approval-actions">
            ${
              this.holding === request.id
                ? html`<span role="status">Approving…</span>
                    <sl-button
                      size="small"
                      data-undo
                      @click=${() => undoHeld('approval:' + request.id)}
                      >Undo</sl-button
                    >`
                : actions
                    .filter((action) => action.id !== 'details')
                    .map(
                      (action) => html`
                        <sl-button
                          class=${`row-${action.id === 'approve' ? 'approve' : 'deny'}`}
                          size="small"
                          variant=${action.variant || 'default'}
                          ?outline=${action.outline === true}
                          ?loading=${action.loading === true}
                          ?disabled=${action.disabled === true}
                          @click=${() => action.onClick?.()}
                        >
                          ${action.label}
                        </sl-button>
                      `
                    )
            }
            <a class="row-details" href=${detailsAction?.href ?? '#'}
              >${detailsAction?.label ?? 'View'}</a
            >
          </div>
        </div>
        ${
          waiting && requestNeedsForm(request)
            ? html`
                <div class="form-summary" role="gridcell">
                  <sl-icon name="ui-checks"></sl-icon>
                  <span
                    >${
                      questionFormSummary(request) ??
                      'This one needs a form filled in'
                    }</span
                  >
                  <a href=${approvalDetailUrl(request)}>Open to answer</a>
                </div>
              `
            : ''
        }
        ${
          this.isQuestion(request) &&
          waiting &&
          !hasExternalDecision(request) &&
          !requestNeedsForm(request)
            ? html`
                <div role="gridcell">
                  <question-answer-panel
                    compact
                    .question=${this.questionText(request)}
                    .options=${request.question_options ?? []}
                    .allowFreeText=${request.allow_free_text === true}
                    .submitting=${this.answeringId === request.id}
                    @question-answer=${(e: CustomEvent<QuestionAnswerDetail>) =>
                      this.handleQuestionAnswer(request, e)}
                    @question-dismiss=${() => this.handleQuestionDismiss(request)}
                  ></question-answer-panel>
                  ${
                    this.answerError
                      ? html`<div class="answer-error">
                          ${this.answerError}
                        </div>`
                      : ''
                  }
                </div>
              `
            : ''
        }
      </div>
    `;
  }
}
