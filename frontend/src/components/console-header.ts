import { memberName } from '../utils/member-name';
import { visibleLine, visibleText } from '../utils/visible-text';
import {
  PersonalNotices,
  markNoticesRead,
  noticeWords,
  personalNotices,
  setPersonalNotices,
  type PersonalNotice,
} from '../utils/personal-notices';
import { callLabel } from '../utils/tool-label';
import { isAbandoned, NO_LONGER_WAITING } from '../utils/approvals';
import { onLiveReturn } from '../utils/live-return';
import './live-notice';
import { tabPoll } from '../services/tab-poll';
import { afterPageReads } from '../utils/after-page-reads';
import { ActivityRefresh, PROMPT_FLOOR_MS } from '../utils/activity-refresh';
import { currentConsoleSession } from '../console-session';
import { randomUuid } from '../utils/random-uuid';
import { getBrandConfig, hasBrandConfig } from '../brand-config';
import { releaseBlogUrl } from '../release-blog';
import { LitElement, html, css, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import './talking-indicator';
import './theme-switcher.ts';
import { consoleMoves } from '../utils/console-moves';
import './console-frame-switch';
import './user-avatar.ts';
import * as api from '../api';
import { REST_API_PREFIX } from '../api-path';
import { LOCATION_CHANGED, Router } from '../router';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import {
  formatFutureRelativeTime,
  formatRelativeTime,
  parseUTCDate,
} from '../utils/date';
import {
  approvalDetailUrl,
  hasExternalDecision,
  isApprovalQuestion,
  hasChangedArguments,
  requestNeedsForm,
  denyConfirmation,
} from '../actions/approval-actions';
import { confirmWithReason } from './confirm-dialog';
import type { ApprovalRequest } from '../types';
import { approvalRequesterName } from '../utils/approval-identity';
import {
  IN_FLIGHT_EXECUTION_STATUSES,
  RUNNING_STATUSES,
} from '../utils/execution';
import {
  ATTENTION_SUMMARY_EVENT,
  formatAttentionSummary,
  readAttentionSummary,
  withLiveApprovalCount,
  type AttentionSummary,
} from '../utils/attention-summary';
import { debugLog } from '../utils/debug';
import { isNewConsole } from '../utils/console-preferences';
import {
  readInboxCounts,
  renewInboxCounts,
  INBOX_COUNT_EVENT,
  routedInboxBadge,
  refreshInboxPolicies,
  inboxBreakdown,
  type InboxCounts,
} from '../console-inbox-item';
import { legacyConsolePath } from '../console-route-aliases';
import { policyPreview, policyReviewLabel } from '../console-inbox-policy';
import { showToast } from './confirm-dialog';

/** Destinations shared by Find and the person menu in the new frame. */
export function personHelpLinks(
  version: string,
  cloudSupport: boolean
): [string, string][] {
  if (!hasBrandConfig()) return [];
  const brand = getBrandConfig();
  const links: [string, string][] = [];
  if (isNewConsole() && consoleMoves().length)
    links.push(['What moved', 'what-moved']);
  if (cloudSupport) links.push(['Ask Preloop support', 'cloud-support']);
  if (brand.docs_url) links.push(['Documentation', brand.docs_url]);
  const changelog = releaseBlogUrl(brand.changelog_url, version);
  if (changelog) links.push(["What's new", changelog]);
  if (brand.report_issue_url)
    links.push(['Report an issue', brand.report_issue_url]);
  return links.filter(([, value]) => {
    if (value === 'cloud-support') return cloudSupport;
    if (value === 'what-moved') return true;
    try {
      return ['https:', 'http:'].includes(
        new URL(value, location.origin).protocol
      );
    } catch {
      return false;
    }
  });
}

export function openPersonHelp(value: string): void {
  if (value === 'what-moved') {
    void import('./what-moved').then((module) => module.openWhatMoved());
    return;
  }
  if (value === 'cloud-support') {
    window.dispatchEvent(new Event('preloop-open-support'));
    return;
  }
  window.open(value, '_blank', 'noopener');
}

/** The sentence for a failed bell decision: the server's words when it sent any. */
function decisionErrorMessage(
  error: unknown,
  action: 'approve' | 'decline' | 'answer'
): string {
  const message = error instanceof Error ? error.message.trim() : '';
  return (
    message ||
    `Could not ${action === 'decline' ? 'deny' : action} the request. Try again.`
  );
}

/**
 * Carries the header's unexpired pending-approval count to the shell, which
 * badges the Approvals nav item. Mirrors `ATTENTION_SUMMARY_EVENT`: the
 * header already owns the approval fetch, so the shell reads the count
 * instead of asking a second time.
 */
export const PENDING_APPROVALS_EVENT = 'preloop-pending-approvals';

/** How long the first bell read waits for a socket that is still connecting. */
export const INITIAL_LIVE_COUNTS_FALLBACK_MS = 3000;

interface UserDetails {
  account_id: string;
  username: string;
  email: string;
  full_name?: string | null;
  avatar_url?: string | null;
}

interface FlowExecution {
  id: string;
  flow_id: string;
  flow_name?: string;
  status: string;
  start_time: string;
  end_time: string | null;
}

type BellCheck = 'checking' | 'ready' | 'failed';

@customElement('console-header')
export class ConsoleHeader extends LitElement {
  @state()
  private _user: UserDetails | null = null;

  /** Drawn as the new frame's 56 px top bar (find and add slots). */
  @property({ type: Boolean, reflect: true, attribute: 'new-frame' })
  newFrame = false;

  /** Empty outside an authorized, resolved Inbox. */
  @property({ attribute: false }) inboxScope = '';
  @property({ attribute: false }) countScope = '';
  @property({ attribute: false }) inboxRevision = '';
  @property({ attribute: false }) canDecide = false;
  @property({ attribute: false }) canViewRuns = false;
  @state() private reviewing = false;
  private reviewOpener?: HTMLElement;
  private previewVersion = 0;
  @state() private reviewCounts?: InboxCounts;
  @state() private countCheck: BellCheck = 'checking';
  private badgeChanged = (): void => {
    if (this.reviewing) this.requestUpdate();
  };
  private countRequest?: AbortController;
  /** The scope whose count is in flight, so nothing asks for it twice. */
  private counting = '';
  private readonly activity = new ActivityRefresh(() => {
    void this.refreshCount(true);
    if (this.reviewing && this.inboxScope) void this.loadPendingApprovals();
  });
  private lastCreation = -Infinity;
  private countTimer?: ReturnType<typeof setTimeout>;

  /** The first count of this visit is due, or was read already. */
  private counted = false;
  private heldScope = '';
  private stopHolding?: () => void;

  /**
   * The first count of a visit waits for the page that is opening: it costs
   * the server more than most pages. The badge shows its last number until
   * then. Later counts, and every change the person makes, do not wait.
   */
  private holdFirstCount(scope: string): boolean {
    if (!this.newFrame || !scope || !this.isConnected) return false;
    if (this.counted) return false;
    if (this.heldScope === scope) return true;
    this.stopHolding?.();
    this.heldScope = scope;
    this.stopHolding = afterPageReads(() => {
      this.countNow();
      void this.refreshCount(true);
    });
    return true;
  }

  /** Somebody waits for the count: read it now. */
  private countNow(): void {
    this.stopHolding?.();
    this.stopHolding = undefined;
    this.heldScope = '';
    this.counted = true;
  }

  private forgetHeldCount(): void {
    this.stopHolding?.();
    this.stopHolding = undefined;
    this.heldScope = '';
    this.counted = false;
  }

  private cancelCount(): void {
    this.countRequest?.abort();
    this.counting = '';
    clearTimeout(this.countTimer);
  }

  private refreshCount(passive = false): Promise<void> {
    const scope = this.countScope || this.inboxScope;
    if (this.holdFirstCount(scope)) return Promise.resolve();
    // The bar, the socket and the page can all ask while one read is out.
    if (this.newFrame && scope && this.isConnected && this.counting === scope)
      return Promise.resolve();
    this.cancelCount();
    if (!this.newFrame || !scope || !this.isConnected) return Promise.resolve();
    this.counting = scope;
    return this.activity.run(() => this.readCount(scope, passive));
  }

  private async readCount(scope: string, passive: boolean): Promise<void> {
    const { signal } = (this.countRequest = new AbortController());
    const cache = currentConsoleSession()?.cache;
    // Inbox and Rules own their reads, including exact links. Avoid a
    // second page of proposals just to refresh a tool count.
    if (cache?.scope.scope.replace(/:as$/, '') === scope) {
      const page = legacyConsolePath(location.pathname);
      if (
        this.reviewing ||
        (!policyPreview(cache) &&
          ![
            '/console/attention',
            '/console/approvals',
            '/console/policies',
          ].includes(page))
      )
        void refreshInboxPolicies(cache);
    }
    try {
      const result = await (passive ? renewInboxCounts : readInboxCounts)(
        {},
        signal
      );
      if (signal.aborted) return;
      if (
        !result ||
        result.scope !== scope ||
        result.count === undefined ||
        !Number.isSafeInteger(result.count) ||
        result.count < 0
      ) {
        this.countFailed();
        return;
      }
      this.reviewCounts = result;
      this.countCheck = 'ready';
      this.publishWaiting(this.inboxScope ? result.count : undefined);
      const expiry = result.next_expiry && Date.parse(result.next_expiry);
      if (expiry && Number.isFinite(expiry)) {
        this.countTimer = setTimeout(
          () => {
            // Clock skew or clustered deadlines can keep returning the same
            // expiry. Share the live-event floor even for overdue responses.
            this.expireCount();
            this.activity.prompt();
          },
          Math.min(Math.max(expiry - Date.now(), 0), 2147483647)
        );
      }
    } catch {
      if (!signal.aborted) this.countFailed();
    } finally {
      if (!signal.aborted) this.counting = '';
    }
  }

  private countFailed(): void {
    this.reviewCounts = undefined;
    this.countCheck = 'failed';
    this.publishWaiting(undefined);
    this.dispatchEvent(new Event('inbox-count-failed'));
  }

  private publishWaiting(count: number | undefined): void {
    this.dispatchEvent(new CustomEvent('inbox-count', { detail: count }));
  }

  @state() private approvalsCheck: BellCheck = 'checking';
  @state() private runsCheck: BellCheck = 'checking';
  @state() private noticesCheck: BellCheck = 'checking';
  private runsRequest = 0;
  private runnerNoticeTimer?: ReturnType<typeof setInterval>;
  private runnerNoticesEnabled = false;
  private runnerNoticeGeneration = 0;
  private pollingRunnerNotices = false;
  private runnerNoticesForbidden = false;
  @state() private notificationPage = 0;
  private static readonly NOTICE_PAGE_SIZE = 10;
  private async refreshRunnerNotices(poll = false): Promise<void> {
    if (document.visibilityState === 'hidden') return;
    if (!this.runnerNoticesEnabled || !this.isConnected) return;
    if (this.pollingRunnerNotices || this.runnerNoticesForbidden) return;
    this.pollingRunnerNotices = true;
    const generation = this.runnerNoticeGeneration;
    // Keep an answered menu steady during the 15-second background poll.
    if (this.noticesCheck !== 'ready') this.noticesCheck = 'checking';
    try {
      const notices = await (poll
        ? tabPoll('runner-notices', () => api.getRunnerOwnerNotices(true))
        : api.getRunnerOwnerNotices());
      if (!this.isConnected || generation !== this.runnerNoticeGeneration)
        return;
      const known = new Set(this._userNotifications.map((n) => n.id));
      this._userNotifications = [
        ...notices
          .filter((n) => !known.has(n.id))
          .map((n) => ({ ...n, type: 'system' as const, read: false })),
        ...this._userNotifications,
      ].slice(0, 100);
      this.noticesCheck = 'ready';
    } catch (error) {
      if (!this.isConnected || generation !== this.runnerNoticeGeneration)
        return;
      this.runnerNoticesForbidden =
        error instanceof api.ApiError && error.status === 403;
      this.noticesCheck = this.runnerNoticesForbidden ? 'ready' : 'failed';
    } finally {
      if (generation === this.runnerNoticeGeneration)
        this.pollingRunnerNotices = false;
    }
  }

  private userRequestVersion = 0;
  private handleIdentityChange = (event: Event): void => {
    if (!api.isTokenRefresh(event)) {
      this.forgetHeldCount();
      this.cancelCount();
      this.reviewCounts = undefined;
      this.closeReview();
      this.previewVersion++;
      this._pendingApprovals = [];
      this._pendingApprovalsLoaded = false;
      this._runningExecutions = [];
      this.runsRequest++;
      this._attentionSummary = null;
      this.resolvedApprovals.clear();
      this.closeApprovalNotifications();
      this._user = null;
      this._userNotifications = [];
      this.notificationPage = 0;
    }
    this.runnerNoticeGeneration += 1;
    this.pollingRunnerNotices = false;
    this.runnerNoticesForbidden = false;
    if (this.runnerNoticesEnabled) this.noticesCheck = 'checking';
    void this.refreshRunnerNotices();
    void this.fetchUserDetails();
  };

  @state()
  private _runningExecutions: FlowExecution[] = [];

  @state()
  private _pendingApprovals: ApprovalRequest[] = [];
  /** True once the pending approvals list has been read from the server. */
  @state()
  private _pendingApprovalsLoaded = false;

  private readonly personalNotices = new PersonalNotices(this);
  constructor() {
    super();
    // They belong to the session of the header that hears about them.
    setPersonalNotices([]);
  }

  /** Shared with the Inbox, which lists and counts the same notices. */
  private get _userNotifications(): PersonalNotice[] {
    return [...personalNotices()];
  }
  private set _userNotifications(next: PersonalNotice[]) {
    setPersonalNotices(next);
  }

  @state()
  private _processingApproval: string | null = null;

  /**
   * Counts published by whoever last derived the attention items (the
   * Overview strip, the Attention page). Until then the link can still
   * show the live number of waiting approvals.
   */
  @state()
  private _attentionSummary: AttentionSummary | null = null;

  private handleAttentionSummary = (event: Event) => {
    this._attentionSummary = (
      event as CustomEvent<AttentionSummary | null>
    ).detail;
  };

  private unsubscribeFlow?: () => void;
  private unsubscribeApprovals?: () => void;
  private unsubscribeNotifications?: () => void;
  private unsubscribeConnectionState?: () => void;
  private approvalExpiryTimer?: ReturnType<typeof setTimeout>;
  private pendingApprovalsRefreshTimer?: ReturnType<typeof setTimeout>;
  private wasConnected = false;
  private loadingPendingApprovals = false;
  private pendingApprovalsReload = false;
  private initialLiveCountsTimer?: ReturnType<typeof setTimeout>;

  private onDecision = (): void => {
    if (!this.newFrame) return;
    // The person changed the queue: an answer already on its way is old.
    this.countNow();
    this.cancelCount();
    this.refreshPendingApprovals();
  };

  private refreshPendingApprovals = (): void => {
    this.pruneAndScheduleApprovalExpiry();
    this.schedulePendingApprovalsRefresh();
  };

  /**
   * Re-read both counts the bell carries: waiting approvals and runs in
   * flight.
   *
   * The executions list used to be loaded once and then maintained from
   * websocket status updates only. A run stopped while it was still queued is
   * never dispatched to an orchestrator, so no status update is ever
   * published for it, and the bell kept counting runs the database had
   * already marked STOPPED. Focus, visibility and reconnect are the three
   * moments where this tab has to assume it missed something.
   */
  private refreshLiveCounts = (): void => {
    // A focus or visibility read already covered the gap, so the connect
    // fallback must not issue those two counts again.
    clearTimeout(this.initialLiveCountsTimer);
    this.initialLiveCountsTimer = undefined;
    if (this.newFrame) {
      this.expireCount();
      this.activity.prompt();
    } else this.refreshPendingApprovals();
    if (!this.newFrame || this.reviewing) void this.loadRunningExecutions();
  };

  private expireCount(): void {
    currentConsoleSession()?.cache.expire('console.inbox.count');
  }

  /**
   * Coalesce focus/visibility/reconnect into one follow-up fetch, and retry
   * if that fetch was requested while a load was already in flight.
   */
  private schedulePendingApprovalsRefresh(): void {
    if (this.pendingApprovalsRefreshTimer !== undefined) return;
    if (!this.newFrame || (this.reviewing && this.inboxScope))
      this.approvalsCheck = 'checking';
    this.pendingApprovalsRefreshTimer = setTimeout(() => {
      this.pendingApprovalsRefreshTimer = undefined;
      void this.loadPendingApprovals();
    }, 0);
  }

  /**
   * First read of the two bell counts.
   *
   * While the socket is still coming up, its CONNECTED callback re-reads both
   * counts anyway (a connect means the gap is unknown). Loading here as well
   * sent `approval-requests?status=pending` and the in-flight executions
   * list twice on every console load (#1590). So wait for that callback,
   * with a short fallback for a socket that does not come up.
   */
  private loadInitialLiveCounts(): void {
    if (this.newFrame) {
      void this.refreshCount();
      return;
    }
    this.runsCheck = this.approvalsCheck = 'checking';
    const state = unifiedWebSocketManager.getState();
    if (
      state === ConnectionState.CONNECTING ||
      state === ConnectionState.RECONNECTING
    ) {
      this.initialLiveCountsTimer = setTimeout(() => {
        this.initialLiveCountsTimer = undefined;
        this.refreshLiveCounts();
      }, INITIAL_LIVE_COUNTS_FALLBACK_MS);
      return;
    }
    void this.loadRunningExecutions();
    void this.loadPendingApprovals();
  }

  private handleVisibilityChange = (): void => {
    if (document.visibilityState === 'visible') {
      this.refreshLiveCounts();
      void this.refreshRunnerNotices();
    }
  };

  // Track notification IDs to prevent duplicates
  private shownExecutionNotifications: Set<string> = new Set();
  private shownApprovalNotifications = new Map<string, Notification>();
  private resolvedNotifications = new Set<Notification>();

  private closeApprovalNotifications(): void {
    for (const notice of this.shownApprovalNotifications.values()) {
      notice.onclick = null;
      notice.close();
    }
    this.shownApprovalNotifications.clear();
    for (const notice of this.resolvedNotifications) notice.close();
    this.resolvedNotifications.clear();
  }

  /**
   * Approvals known to be resolved, each stamped with the number of pending
   * list fetches that had started when the resolution arrived.
   *
   * A fetch that started before the resolution can still answer with the row
   * as `pending` (the server read it before the decision landed), and
   * applying that answer would resurrect a row the bell has already dropped.
   * Ids are forgotten once a fetch that started after the resolution has
   * answered. That fetch only runs on initial load, focus, visibility, or
   * websocket reconnect, so a tab that stays focused holds one entry per
   * resolution until then. The bell list and badge do not wait on this map:
   * the websocket drops a handled row immediately.
   */
  private resolvedApprovals: Map<string, number> = new Map();

  /** How many pending list fetches have started in this tab. */
  private approvalFetchesStarted = 0;

  static styles = css`
    :host {
      display: block;
    }
    /* Overview owns the primary link, including while its inputs load. */
    :host([overview]) a[href='/console/attention'] {
      display: none;
    }
    .header-container {
      display: flex;
      justify-content: flex-end;
      align-items: center;
      padding: 0.4rem;
      border-bottom: 1px solid var(--console-hairline);
    }
    /* The new frame has account, Find, Add and the person menu. */
    :host([new-frame]) .header-container {
      height: 56px;
      box-sizing: border-box;
      padding: 0 24px;
      gap: 12px;
      justify-content: flex-start;
    }
    :host([new-frame]) .nav-toggle {
      margin-right: 0;
    }
    :host([new-frame]) .user-menu {
      flex: 1;
      flex-wrap: nowrap;
    }
    :host([new-frame]) .grow {
      flex: 1;
    }
    :host(:not([new-frame])) .grow {
      display: none;
    }
    @media (max-width: 767px) {
      :host([new-frame]) .header-container {
        height: 54px;
        padding: 0 8px;
        gap: 6px;
      }
      /* Find hides its own field here; its dialog must still open from
         the phone bar, so the slot itself stays rendered. */
      :host([new-frame]) ::slotted([slot='find']) {
        width: auto;
      }
    }
    .nav-toggle {
      display: flex;
      align-items: center;
      margin-right: auto;
    }
    .nav-toggle sl-icon-button {
      font-size: 1.5rem;
    }
    .user-menu {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
      justify-content: flex-end;
      min-width: 0;
    }
    /* The bell is the only icon button in this row, and at 1.8rem it drew a
       28.8px glyph in a 45px box: larger than the 24px nav toggle beside it
       and taller than the 32px avatar, so it read as the loudest thing in a
       header that is mostly quiet. A bell is a tall glyph (its ink fills the
       Bootstrap Icons box, unlike the hamburger's three short rules), so
       optical parity is a smaller size than the nav toggle's, not the same
       one: 1.375rem is 22px of glyph in a 38px box. The size lives here
       rather than in a one-off icon, so the glyph stays the plain bell
       every product uses for notifications. */
    .user-menu sl-icon-button {
      font-size: 1.375rem;
    }
    .theme-switcher-container {
      padding: 0.5rem 1rem;
    }
    .user-menu-trigger {
      display: inline-flex;
      align-items: center;
      padding: 0;
      border: none;
      border-radius: 50%;
      background: none;
      cursor: pointer;
      color: inherit;
      font: inherit;
    }
    .user-menu-trigger:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: var(--sl-focus-ring-offset);
    }
    sl-menu:has(> console-frame-switch:not([hidden])) {
      max-width: calc(100vw - var(--sl-spacing-medium));
      overflow-wrap: anywhere;
    }
    @media (max-width: 767px) {
      sl-menu:has(> console-frame-switch:not([hidden])) {
        width: calc(100vw - var(--sl-spacing-medium));
      }
    }
    /* Today's frame keeps its own sizes; only the new frame's person menu
       gets 44 px targets and the frame's 14 px type. */
    :host([new-frame]) .person-menu {
      --sl-font-size-medium: 14px;
      font-size: 14px;
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host([new-frame])
        sl-dropdown:has(console-frame-switch:not([hidden]))
        .user-menu-trigger,
      :host([new-frame])
        sl-menu:has(> console-frame-switch:not([hidden]))
        sl-menu-item::part(base) {
        min-width: 44px;
        min-height: 44px;
        align-items: center;
      }
    }
    .user-info {
      padding: 0.5rem 1rem;
      line-height: 1.4;
    }
    .user-name {
      font-weight: bold;
    }
    .user-email {
      color: var(--console-meta-color);
    }
    .attention-link {
      display: inline-flex;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      color: var(--sl-color-warning-700);
      background: var(--sl-color-warning-50);
      font-size: var(--sl-font-size-small);
      border-radius: var(--sl-border-radius-pill);
      text-decoration: none;
    }
    .attention-link:hover {
      text-decoration: underline;
    }
    .attention-count {
      font-weight: 600;
    }
    .bell-status {
      padding: var(--sl-spacing-medium);
      font-size: var(--sl-font-size-small);
    }
    .bell-status sl-spinner {
      margin-right: var(--sl-spacing-small);
    }
    .notice-pages {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      font-size: var(--sl-font-size-small);
    }
    sl-dropdown[hidden] {
      display: none;
    }
    .notification-button {
      position: relative;
    }
    .user-menu-trigger {
      position: relative;
    }
    .notice-words {
      font-weight: 600;
    }
    .notification-badge {
      position: absolute;
      /* The avatar is positioned too and would paint over the number. */
      z-index: 1;
      top: -4px;
      right: -4px;
      min-width: 18px;
      height: 18px;
      padding: 0 4px;
      font-size: 0.7rem;
      font-weight: 600;
      line-height: 18px;
      text-align: center;
      color: white;
      background-color: var(--sl-color-danger-500);
      border-radius: 9px;
    }
    /* Never wider than a phone: a fixed 380px overflowed 360-375px screens. */
    .notification-dropdown {
      min-width: min(380px, calc(100vw - 16px));
      max-width: min(420px, calc(100vw - 16px));
      max-height: min(500px, calc(100dvh - 100px));
      overflow-y: auto;
      /* A popover is the one thing allowed on the raised rung. */
      background: var(--console-surface-raised);
      border: 1px solid var(--console-hairline);
      border-radius: var(--console-card-radius);
      box-shadow: var(--console-raised-shadow);
    }
    .notification-section {
      border-bottom: 1px solid var(--console-hairline);
    }
    .dropdown-footer {
      border-top: 1px solid var(--console-hairline);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      position: sticky;
      bottom: 0;
      background: var(--console-surface-raised);
    }
    .help-menu sl-menu-item a {
      color: inherit;
      font: inherit;
      text-decoration: none;
    }

    .dropdown-footer a {
      color: var(--console-link-color);
      font-size: var(--sl-font-size-small);
      text-decoration: none;
    }
    .dropdown-footer a:hover {
      text-decoration: underline;
    }
    .notification-section:last-child {
      border-bottom: none;
    }
    .section-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0.75rem 1rem;
      background-color: transparent;
      border-bottom: 1px solid var(--console-hairline);
    }
    .section-title {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      font-weight: 600;
      font-size: 0.875rem;
      color: var(--sl-color-neutral-700);
    }
    .section-count {
      font-size: 0.75rem;
      color: var(--console-meta-color);
    }
    .section-link {
      font-size: 0.75rem;
      color: var(--console-link-color);
      text-decoration: none;
      cursor: pointer;
    }
    .section-link:hover {
      text-decoration: underline;
    }
    .execution-list,
    .approval-list,
    .notification-list {
      max-height: 200px;
      overflow-y: auto;
    }
    sl-dialog .approval-list {
      max-height: none;
      overflow-wrap: anywhere;
    }
    sl-dialog .section-link {
      display: inline-flex;
      align-items: center;
      min-height: 32px;
    }
    sl-dialog > .no-items {
      margin-bottom: 0;
    }

    @media (max-width: 767px) {
      sl-dialog::part(panel) {
        width: 100vw;
        height: 100dvh;
        max-width: none;
        max-height: none;
        border-radius: 0;
      }
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-dialog .section-link,
      sl-dialog .approval-actions sl-button::part(base),
      sl-dialog::part(close-button__base) {
        min-height: 44px;
        min-width: 44px;
      }
    }
    .execution-item,
    .approval-item,
    .notification-item {
      padding: 0.75rem 1rem;
      cursor: pointer;
      border-bottom: 1px solid var(--console-hairline);
    }
    .execution-item:last-child,
    .approval-item:last-child,
    .notification-item:last-child {
      border-bottom: none;
    }
    .execution-item:hover,
    .approval-item:hover,
    .notification-item:hover {
      background-color: var(--console-hover-tint);
    }
    .execution-name,
    .approval-name,
    .notification-title {
      font-weight: 500;
      margin-bottom: 0.25rem;
      font-size: 0.875rem;
    }
    /* The tool name is the approval row's link: it reads as the title. */
    a.approval-name {
      display: block;
      color: inherit;
      text-decoration: none;
    }
    a.approval-name:hover {
      text-decoration: underline;
    }
    .section-link:focus-visible,
    a.approval-name:focus-visible,
    .execution-item:focus-visible,
    .notification-item:focus-visible {
      outline: var(--sl-focus-ring);
      outline-offset: calc(-1 * var(--sl-focus-ring-width));
    }
    .execution-time,
    .approval-time,
    .notification-time {
      font-size: 0.75rem;
      color: var(--console-meta-color);
    }
    .approval-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-top: 0.5rem;
    }
    .approval-actions sl-button {
      font-size: 0.75rem;
    }
    .notification-item.unread {
      background-color: color-mix(
        in srgb,
        var(--sl-color-primary-500) 10%,
        transparent
      );
    }
    .notification-item.unread::before {
      content: '';
      position: absolute;
      left: 0;
      top: 0;
      bottom: 0;
      width: 3px;
      background-color: var(--sl-color-primary-500);
    }
    .notification-item {
      position: relative;
    }
    .no-items {
      padding: 1rem;
      text-align: center;
      color: var(--console-meta-color);
      font-size: 0.875rem;
    }
    .empty-state {
      padding: 2rem 1rem;
      text-align: center;
      color: var(--console-meta-color);
    }
    .empty-state sl-icon {
      font-size: 2rem;
      margin-bottom: 0.5rem;
      opacity: 0.5;
    }
    .theme-switcher-container {
      text-align: center;
    }
  `;

  private loadNoticeFeatures(): void {
    this.runnerNoticesForbidden = false;
    this.noticesCheck = 'checking';
    this.runnerNoticesEnabled = false;
    void api
      .getFeatures()
      .then((features) => {
        if (!this.isConnected) return;
        this.serverVersion = features.server_version || '';
        this.productVersion =
          features.product_version || features.server_version || '';
        this.cloudSupport = features.features?.cloud_support === true;
        this.runnerNoticesEnabled = features.features?.runner_sharing === true;
        if (!this.runnerNoticesEnabled) {
          this.noticesCheck = 'ready';
          return;
        }
        void this.refreshRunnerNotices();
        clearInterval(this.runnerNoticeTimer);
        this.runnerNoticeTimer = setInterval(
          () => void this.refreshRunnerNotices(true),
          15000
        );
      })
      .catch(() => {
        this.noticesCheck = 'failed';
      });
  }

  private get offersReview(): boolean {
    return (
      this.newFrame &&
      (!!this.countScope ||
        !!this.inboxScope ||
        this.canViewRuns ||
        this._userNotifications.length > 0)
    );
  }

  /** Keep the active page and its drafts while reviewing a few decisions. */
  private openReview(opener?: HTMLElement): void {
    if (!this.offersReview || this.reviewing) return;
    this.reviewOpener = opener;
    this.countCheck = this.countScope || this.inboxScope ? 'checking' : 'ready';
    this.reviewing = true;
    this.countNow();
    this.approvalsCheck = this.inboxScope ? 'checking' : 'ready';
    this.runsCheck = this.canViewRuns ? 'checking' : 'ready';
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector('sl-dialog')?.show()
    );
    this._pendingApprovals = [];
    this._runningExecutions = [];
    this.showNotificationPage(0);
    this.refreshPendingApprovals();
    void this.loadRunningExecutions();
  }

  private closeReview = (): void => {
    if (!this.reviewing) return;
    this.reviewing = false;
    this.reviewOpener = undefined;
    this.previewVersion++;
    this._pendingApprovals = [];
  };

  /** Only a dialog dismissal should move focus. Navigation and revocation
   * close the preview without pulling focus back to the previous page. */
  private dismissReview(event: Event): void {
    if (event.target !== event.currentTarget || !this.reviewing) return;
    const opener = this.reviewOpener;
    this.closeReview();
    const trigger =
      this.renderRoot.querySelector<HTMLElement>('.user-menu-trigger');
    (opener?.isConnected ? opener : trigger)?.focus({ preventScroll: true });
  }

  private reviewShortcut = (event: KeyboardEvent): void => {
    if (
      this.offersReview &&
      event.altKey &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.shiftKey &&
      (event.code === 'KeyI' || event.key.toLowerCase() === 'i') &&
      !event.defaultPrevented &&
      !event.isComposing &&
      !event.repeat
    ) {
      event.preventDefault();
      let opener = document.activeElement;
      while (opener?.shadowRoot?.activeElement)
        opener = opener.shadowRoot.activeElement;
      this.openReview(
        opener instanceof HTMLElement &&
          opener !== document.body &&
          !this.renderRoot.contains(opener)
          ? opener
          : undefined
      );
    }
  };

  /** Bring the deferred socket fallback forward only on first open. */
  private openBell(): void {
    this.showNotificationPage(0);
    if (this.initialLiveCountsTimer !== undefined) this.refreshLiveCounts();
  }

  private retryChecks(): void {
    if (this.approvalsCheck === 'failed') void this.loadPendingApprovals();
    else if (this.countCheck === 'failed') void this.refreshCount();
    if (this.runsCheck === 'failed') void this.loadRunningExecutions();
    if (this.noticesCheck === 'failed') {
      if (this.runnerNoticesEnabled) void this.refreshRunnerNotices();
      else this.loadNoticeFeatures();
    }
  }

  async connectedCallback() {
    super.connectedCallback();
    this.phone.addEventListener('change', this.redraw);
    this._attentionSummary = readAttentionSummary();
    window.addEventListener(
      ATTENTION_SUMMARY_EVENT,
      this.handleAttentionSummary as EventListener
    );
    window.addEventListener('focus', this.refreshLiveCounts);
    window.addEventListener(LOCATION_CHANGED, this.closeReview);
    window.addEventListener('keydown', this.reviewShortcut);
    window.addEventListener(INBOX_COUNT_EVENT, this.badgeChanged);
    window.addEventListener(api.APPROVAL_DECIDED, this.onDecision);
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    this.pruneAndScheduleApprovalExpiry();
    this.fetchUserDetails();
    window.addEventListener('auth-change', this.handleIdentityChange);
    this.loadNoticeFeatures();
    this.connectToFlowUpdates();
    this.connectToApprovalUpdates();
    this.connectToNotificationUpdates();
    this.loadInitialLiveCounts();
    // No desktop-notification prompt here. A permission dialog before the
    // person has done anything is denied out of hand (and browsers demote
    // sites that do it), after which approval alerts can never be shown.
    // The bell asks when it is clicked, which is a deliberate act.
  }

  disconnectedCallback() {
    this.forgetHeldCount();
    this.cancelCount();
    this.activity.reset();
    this.lastCreation = -Infinity;
    this.closeReview();
    this.closeApprovalNotifications();
    super.disconnectedCallback();
    this.phone.removeEventListener('change', this.redraw);
    this.userRequestVersion += 1;
    this.runnerNoticeGeneration += 1;
    this.pollingRunnerNotices = false;
    clearInterval(this.runnerNoticeTimer);
    window.removeEventListener('auth-change', this.handleIdentityChange);
    window.removeEventListener(
      ATTENTION_SUMMARY_EVENT,
      this.handleAttentionSummary as EventListener
    );
    this.unsubscribeFlow?.();
    this.unsubscribeApprovals?.();
    this.unsubscribeNotifications?.();
    this.unsubscribeConnectionState?.();
    window.removeEventListener('focus', this.refreshLiveCounts);
    window.removeEventListener(LOCATION_CHANGED, this.closeReview);
    window.removeEventListener('keydown', this.reviewShortcut);
    window.removeEventListener(INBOX_COUNT_EVENT, this.badgeChanged);
    window.removeEventListener(api.APPROVAL_DECIDED, this.onDecision);
    this.previewVersion++;
    document.removeEventListener(
      'visibilitychange',
      this.handleVisibilityChange
    );
    clearTimeout(this.approvalExpiryTimer);
    this.approvalExpiryTimer = undefined;
    clearTimeout(this.pendingApprovalsRefreshTimer);
    this.pendingApprovalsRefreshTimer = undefined;
    clearTimeout(this.initialLiveCountsTimer);
    this.initialLiveCountsTimer = undefined;
  }

  protected willUpdate(changed: PropertyValues): void {
    if (
      (changed.has('newFrame') && changed.get('newFrame') !== undefined) ||
      (changed.has('countScope') && changed.get('countScope') !== undefined) ||
      // The first revision only names the access this count already has.
      (changed.has('inboxRevision') && !!changed.get('inboxRevision')) ||
      (changed.has('inboxScope') && changed.get('inboxScope') !== undefined)
    ) {
      this.cancelCount();
      this.reviewCounts = undefined;
      this.closeReview();
      this.previewVersion++;
      this._pendingApprovals = [];
      this._runningExecutions = [];
      this.runsRequest++;
      this.activity.reset();
      this.lastCreation = -Infinity;
      if (this.newFrame) {
        void this.loadPendingApprovals();
        if (this.reviewing) void this.loadRunningExecutions();
      } else this.refreshLiveCounts();
    }
  }

  /**
   * Drop expired rows and arm the next deadline after the current update.
   * Pruning here (rather than in `willUpdate`) avoids mutating
   * `_pendingApprovals` mid-cycle, which would dirty the same update pass.
   */
  protected updated(changed: PropertyValues): void {
    if (
      !changed.has('_pendingApprovals') &&
      !(changed.has('newFrame') && !this.newFrame)
    )
      return;
    this.pruneAndScheduleApprovalExpiry();
  }

  private unexpiredPendingApprovals(): ApprovalRequest[] {
    return this._pendingApprovals.filter((approval) =>
      this.isUnexpiredPendingApproval(approval)
    );
  }

  private pruneAndScheduleApprovalExpiry(): void {
    clearTimeout(this.approvalExpiryTimer);
    this.approvalExpiryTimer = undefined;
    if (!this.isConnected) return;

    if (this.newFrame) return;
    const pending = this.unexpiredPendingApprovals();
    if (pending.length !== this._pendingApprovals.length) {
      this._pendingApprovals = pending;
    }
    this.publishPendingApprovalsCount(pending.length);
    const nextExpiry = pending.reduce((earliest, approval) => {
      if (!approval.expires_at) return earliest;
      return Math.min(earliest, parseUTCDate(approval.expires_at).getTime());
    }, Infinity);
    if (Number.isFinite(nextExpiry)) {
      // One timer for the nearest deadline, capped to the browser's signed
      // 32-bit delay limit. Long deadlines are rescheduled when it fires.
      this.approvalExpiryTimer = setTimeout(
        () => this.pruneAndScheduleApprovalExpiry(),
        Math.min(Math.max(nextExpiry - Date.now(), 1), 2_147_483_647)
      );
    }
  }

  /**
   * Tell the shell how many unexpired pending approvals this tab knows about,
   * so the Approvals nav badge tracks the same count as the bell without a
   * second approval fetch in the shell.
   */
  private publishPendingApprovalsCount(count: number): void {
    // The new console badges the routed queue, not every pending approval:
    // the same count as Inbox and Home, read from the server.
    if (isNewConsole()) return;
    window.dispatchEvent(
      new CustomEvent<number>(PENDING_APPROVALS_EVENT, { detail: count })
    );
  }

  private async loadRunningExecutions() {
    if (!this.isConnected || (this.newFrame && !this.canViewRuns)) return;
    const request = ++this.runsRequest;
    this.runsCheck = 'checking';
    try {
      const rows = await api.getFlowExecutions({
        limit: 10,
        status: [...IN_FLIGHT_EXECUTION_STATUSES],
      });
      if (!this.isConnected || request !== this.runsRequest) return;
      // The list the server answers with is the truth about what is in
      // flight, including the runs that left the set while this tab was
      // away. Filtering again costs nothing and keeps a terminal row out of
      // the count if a cached or widened response ever carries one.
      this._runningExecutions = (rows || []).filter((execution) =>
        RUNNING_STATUSES.has(execution?.status)
      );
      this.runsCheck = 'ready';
    } catch (error) {
      if (request !== this.runsRequest) return;
      if (error instanceof api.ApiError && error.status === 403) {
        this._runningExecutions = [];
        this.runsCheck = 'ready';
        return;
      }
      this.runsCheck = 'failed';
      console.error('Failed to load running executions:', error);
    }
  }

  private async loadPendingApprovals() {
    if (!this.isConnected) return;
    if (this.newFrame) {
      void this.refreshCount();
      if (!this.reviewing || !this.inboxScope) return;
    }
    if (this.loadingPendingApprovals) {
      this.pendingApprovalsReload = true;
      return;
    }
    const version = this.previewVersion;
    this.loadingPendingApprovals = true;
    this.approvalsCheck = 'checking';
    try {
      do {
        this.pendingApprovalsReload = false;
        const startedAt = ++this.approvalFetchesStarted;
        const approvals: ApprovalRequest[] = await api.listApprovalRequests({
          status: 'pending',
          awaiting_me: true,
          ...(this.newFrame && { inbox: true, limit: 10 }),
        });
        if (!this.isConnected || version !== this.previewVersion) return;
        this._pendingApprovals = approvals.filter(
          (approval) =>
            this.isUnexpiredPendingApproval(approval) &&
            !approval.my_decision &&
            !this.resolvedApprovals.has(approval.id)
        );
        this.forgetApprovalsSettledBefore(startedAt);
        this._pendingApprovalsLoaded = true;
      } while (this.pendingApprovalsReload && this.isConnected);
      if (this.pendingApprovalsRefreshTimer === undefined)
        this.approvalsCheck = 'ready';
    } catch (error) {
      if (version !== this.previewVersion) return;
      if (this.newFrame) this._pendingApprovals = [];
      // A member without approval access has no list to check. A 401 can
      // follow a transient token refresh failure and remains retryable.
      if (error instanceof api.ApiError && error.status === 403) {
        this._pendingApprovals = [];
        this._pendingApprovalsLoaded = true;
        this.approvalsCheck = 'ready';
        return;
      }
      this.approvalsCheck = 'failed';
      console.error('Failed to load pending approvals:', error);
    } finally {
      this.loadingPendingApprovals = false;
      if (this.pendingApprovalsReload && this.isConnected) {
        void this.loadPendingApprovals();
      }
    }
  }

  private async handleApprove(
    approvalId: string,
    event: Event,
    selectedOption?: string
  ) {
    event.stopPropagation();
    this._processingApproval = approvalId;
    const seen = this._pendingApprovals.find(({ id }) => id === approvalId);
    try {
      const response = await api.approveRequest(approvalId, {
        arguments_version: seen?.arguments_version,
        ...(selectedOption !== undefined && {
          selected_option: selectedOption,
        }),
      });
      if (response?.status !== 'pending') this.markApprovalResolved(approvalId);
      else this.refreshPendingApprovals();
    } catch (error) {
      console.error('Failed to approve request:', error);
      // An expired request, a missing permission or a quorum rule all fail
      // here. A row that silently stays put looks like a broken button.
      showToast(
        decisionErrorMessage(
          error,
          selectedOption === undefined ? 'approve' : 'answer'
        ),
        'danger'
      );
    } finally {
      this._processingApproval = null;
    }
  }

  private async handleDecline(approvalId: string, event: Event) {
    event.stopPropagation();
    const request = this._pendingApprovals.find(({ id }) => id === approvalId);
    if (!request) return;
    const comment = await confirmWithReason(
      denyConfirmation({
        tool: request.tool_name,
        agent: request.managed_agent_name,
      }),
      request.require_reason
    );
    if (
      comment === null ||
      !this._pendingApprovals.some(({ id }) => id === approvalId)
    )
      return;
    this._processingApproval = approvalId;
    try {
      const response = await api.declineRequest(approvalId, {
        comment: comment || null,
      });
      if (response?.status !== 'pending') this.markApprovalResolved(approvalId);
      else this.refreshPendingApprovals();
    } catch (error) {
      console.error('Failed to decline request:', error);
      showToast(decisionErrorMessage(error, 'decline'), 'danger');
    } finally {
      this._processingApproval = null;
    }
  }

  /**
   * Drop a resolved approval from the bell, whoever resolved it.
   *
   * A handled approval is not a notification: approved, declined, expired or
   * cancelled, by a human, a rule, a policy bypass or a timeout, it is off
   * the list and out of the badge the moment its resolution arrives, with no
   * acknowledgement asked of anybody. The trail of what happened lives in the
   * Approvals page history and the audit timeline, which is where an operator
   * can read it later without carrying an unread count around.
   *
   * The id is remembered so a list fetch that was already in flight cannot
   * answer this row back into the bell. Unknown ids are recorded the same
   * way, which makes a resolution for something this tab never carried
   * (another operator's request) a no-op here.
   */
  private markApprovalResolved(approvalId: string | undefined): void {
    if (!approvalId) return;
    this.shownApprovalNotifications.get(approvalId)?.close();
    this.shownApprovalNotifications.delete(approvalId);
    if (!this.newFrame || this.reviewing)
      this.resolvedApprovals.set(approvalId, this.approvalFetchesStarted);
    const remaining = this._pendingApprovals.filter(
      (approval) => approval.id !== approvalId
    );
    if (remaining.length !== this._pendingApprovals.length) {
      this._pendingApprovals = remaining;
    }
  }

  /**
   * Forget resolutions the server has since confirmed.
   *
   * A fetch numbered `fetchSequence` started after every resolution stamped
   * with a lower number, so its answer already reflects them and the ids no
   * longer have to be held back.
   */
  private forgetApprovalsSettledBefore(fetchSequence: number): void {
    for (const [id, resolvedAt] of this.resolvedApprovals) {
      if (resolvedAt < fetchSequence) {
        this.resolvedApprovals.delete(id);
      }
    }
  }

  private markNotificationAsRead(notificationId: string) {
    markNoticesRead(notificationId);
  }

  /**
   * Open what the notification is about, then mark it read. A bell item that
   * names an approval and goes nowhere when clicked is a dead end.
   */
  private handleNotificationClick(notification: PersonalNotice) {
    this.markNotificationAsRead(notification.id);
    if (notification.href) {
      Router.go(notification.href);
    }
  }

  /**
   * The published attention counts, with approvals taken from this header's
   * live list: the sidebar's Approvals badge reads that list too, so the
   * Attention link and sidebar cannot disagree about the same approval.
   */
  private liveAttentionSummary(): AttentionSummary | null {
    // A live request can arrive before the first list response.
    if (!this._pendingApprovalsLoaded && !this._pendingApprovals.length)
      return this._attentionSummary;
    return withLiveApprovalCount(
      this._attentionSummary,
      this.unexpiredPendingApprovals().length
    );
  }

  private connectToFlowUpdates() {
    this.unsubscribeFlow = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message) => {
        if (this.newFrame && !this.canViewRuns) return;
        debugLog('Console header received flow update:', message);

        // Handle new execution
        if (message.type === 'execution_started') {
          const newExecution: FlowExecution = {
            id: message.execution_id,
            flow_id: message.flow_id,
            status: message.payload?.status || 'PENDING',
            start_time: message.timestamp,
            end_time: null,
            flow_name: message.payload?.flow_name,
          };

          // Add to running executions if not already there
          const exists = this._runningExecutions.some(
            (exec) => exec.id === newExecution.id
          );
          if (!exists) {
            this._runningExecutions = [
              newExecution,
              ...this._runningExecutions,
            ];
            // Show desktop notification for new execution
            this.showExecutionNotification(newExecution);
          }
        }

        // Handle status updates
        if (message.type === 'status_update' && message.execution_id) {
          const status = message.payload?.status;
          const executionIndex = this._runningExecutions.findIndex(
            (exec) => exec.id === message.execution_id
          );

          if (executionIndex !== -1) {
            // If status is no longer running/pending, remove from list
            if (
              status !== 'RUNNING' &&
              status !== 'PENDING' &&
              status !== 'STARTING' &&
              status !== 'INITIALIZING'
            ) {
              const finishedExecution = this._runningExecutions[executionIndex];
              this._runningExecutions = [
                ...this._runningExecutions.slice(0, executionIndex),
                ...this._runningExecutions.slice(executionIndex + 1),
              ];
              // Show desktop notification for finished execution
              this.showExecutionFinishedNotification(finishedExecution, status);
            } else {
              // Update the execution
              const updatedExecution = {
                ...this._runningExecutions[executionIndex],
                status: status,
                end_time: message.payload?.end_time || null,
              };
              this._runningExecutions = [
                ...this._runningExecutions.slice(0, executionIndex),
                updatedExecution,
                ...this._runningExecutions.slice(executionIndex + 1),
              ];
            }
          }
        }
      }
    );

    // Track connection state
    const unwatch = onLiveReturn(() => {
      if (this.newFrame) this.refreshLiveCounts();
    });
    const unsubscribe = unifiedWebSocketManager.onStateChange((state) => {
      if (state === ConnectionState.CONNECTED && this.newFrame) {
        // The first connection follows the count this bar has just asked
        // for. Look once more later for what fell between the two.
        const first = !this.wasConnected;
        this.wasConnected = true;
        // A later one is a return: `onLiveReturn` spreads those reads.
        if (first) this.activity.request();
      } else if (state === ConnectionState.CONNECTED) {
        // A reconnect means the gap is unknown: both counts are re-read
        // rather than waited on, since the updates missed are gone. This
        // is also the first read when the header mounted mid-connect.
        clearTimeout(this.initialLiveCountsTimer);
        this.initialLiveCountsTimer = undefined;
        this.refreshLiveCounts();
      }
    });
    this.unsubscribeConnectionState = () => {
      unwatch();
      unsubscribe();
    };
  }

  private connectToApprovalUpdates() {
    this.unsubscribeApprovals = unifiedWebSocketManager.subscribe(
      'approvals',
      (message) => {
        if (this.newFrame && !this.inboxScope) return;
        const account =
          currentConsoleSession()?.cache.scope.account ??
          this._user?.account_id;
        if (message.account_id != null && message.account_id !== account)
          return;
        debugLog('Console header received approval update:', message);
        // An event can affect any page, including a request never in the bell.
        if (this.newFrame) {
          this.expireCount();
          const created = message.type === 'approval_created';
          const now = Date.now();
          const first = created && now - this.lastCreation >= PROMPT_FLOOR_MS;
          if (created) this.lastCreation = now;
          // Ask the server for the first recipient-filtered count immediately.
          // Further arrivals in a burst share the next scheduled read.
          if (first && !this.counting && !document.hidden) {
            this.countNow();
            void this.loadPendingApprovals();
          } else this.activity.prompt();
        }

        // Handle new approval request
        if (message.type === 'approval_created') {
          const newApproval: ApprovalRequest = {
            id: message.approval_request_id,
            account_id: message.account_id,
            tool_configuration_id: message.tool_configuration_id ?? null,
            approval_workflow_id: message.approval_workflow_id,
            resolved_at: null,
            approver_comment: null,
            tool_name: message.tool_name,
            called_name: message.called_name,
            tool_args: message.tool_args || {},
            is_question: message.is_question,
            question: message.question,
            question_options: message.question_options,
            allow_free_text: message.allow_free_text,
            question_schema: message.question_schema,
            has_answer_form: message.has_answer_form,
            require_reason: message.require_reason,
            status: 'pending',
            requested_at: message.requested_at || new Date().toISOString(),
            expires_at: message.expires_at,
            execution_id: message.execution_id,
            agent_reasoning: message.agent_reasoning,
            managed_agent_name: message.managed_agent_name || null,
          };

          // Add to pending approvals if not already there
          const exists = this._pendingApprovals.some(
            (approval) => approval.id === newApproval.id
          );
          if (
            !exists &&
            !this.resolvedApprovals.has(newApproval.id) &&
            this.isUnexpiredPendingApproval(newApproval)
          ) {
            // The new preview accepts only the recipient-filtered server rows.
            // An event too large for the broker arrives without the call's
            // details, so the list is read again instead.
            if (
              !this.newFrame &&
              (message.details_omitted ||
                (!message.has_answer_form &&
                  !message.is_question &&
                  message.require_reason == null))
            )
              void this.loadPendingApprovals();
            else if (!this.newFrame)
              this._pendingApprovals = [newApproval, ...this._pendingApprovals];
            // Show desktop notification for new approval request
            void this.showApprovalNotification(newApproval);
          }
        }

        // Handle approval resolution (approved, declined, expired, cancelled)
        if (
          message.type === 'approval_approved' ||
          message.type === 'approval_declined' ||
          message.type === 'approval_expired' ||
          message.type === 'approval_cancelled'
        ) {
          // A desktop notification is transient and uncounted, so it can
          // still announce the outcome.
          this.showApprovalResolvedNotification(
            message.approval_request_id,
            message.tool_name || 'Tool',
            message.type
          );
          // Out of the list and out of the badge, with nothing left to
          // acknowledge.
          this.markApprovalResolved(message.approval_request_id);
        }
      }
    );
  }

  /**
   * Feed the bell from account events on the 'system' channel.
   *
   * These notifications are session-only: there is no endpoint that lists
   * past ones, so the bell starts empty on every page load and fills as
   * events arrive.
   */
  private connectToNotificationUpdates() {
    this.unsubscribeNotifications = unifiedWebSocketManager.subscribe(
      'system',
      (message) => {
        // Handle notification-type messages
        if (
          message.type === 'team_member_added' ||
          message.type === 'policy_assigned' ||
          message.type === 'role_changed'
        ) {
          const notification: PersonalNotice = {
            id: message.id || randomUuid(),
            type: this.mapMessageTypeToNotificationType(message.type),
            title: message.title || this.getNotificationTitle(message.type),
            message: message.message || '',
            created_at: message.timestamp || new Date().toISOString(),
            read: false,
            metadata: message.payload,
          };
          this._userNotifications = [notification, ...this._userNotifications];
        }
      }
    );
  }

  private mapMessageTypeToNotificationType(
    messageType: string
  ): PersonalNotice['type'] {
    const typeMap: Record<string, PersonalNotice['type']> = {
      team_member_added: 'team_added',
      team_member_removed: 'team_removed',
      policy_assigned: 'policy_added',
      policy_unassigned: 'policy_removed',
      role_changed: 'role_changed',
    };
    return typeMap[messageType] || 'system';
  }

  private getNotificationTitle(messageType: string): string {
    const titleMap: Record<string, string> = {
      team_member_added: 'Added to Team',
      team_member_removed: 'Removed from Team',
      policy_assigned: 'Rule assigned',
      policy_unassigned: 'Rule removed',
      role_changed: 'Role Updated',
    };
    return titleMap[messageType] || 'System Notification';
  }

  // ============================================
  // Desktop Notification Methods
  // ============================================

  /**
   * Request notification permission from the browser if not already granted.
   */
  private async requestNotificationPermission(): Promise<void> {
    if (!('Notification' in window)) {
      debugLog('Desktop notifications not supported in this browser');
      return;
    }

    if (Notification.permission === 'default') {
      try {
        const permission = await Notification.requestPermission();
        debugLog(`Notification permission: ${permission}`);
      } catch (error) {
        console.error('Failed to request notification permission:', error);
      }
    }
  }

  /**
   * Show desktop notification when a flow execution starts.
   */
  private showExecutionNotification(execution: FlowExecution): void {
    if (!('Notification' in window)) {
      debugLog('[Notification] Browser does not support Notification API');
      return;
    }

    // This runs from a websocket message, not a user gesture. Browsers
    // ignore a permission prompt raised from one (and may hold it against
    // the site), so permission is only ever asked for from the bell click.
    if (Notification.permission !== 'granted') {
      debugLog(
        `[Notification] Permission not granted (current: ${Notification.permission}); not showing`
      );
      return;
    }

    // Prevent duplicate notifications for the same execution
    if (this.shownExecutionNotifications.has(execution.id)) {
      debugLog(`[Notification] Already shown for execution ${execution.id}`);
      return;
    }
    this.shownExecutionNotifications.add(execution.id);
    debugLog(
      `[Notification] Showing start notification for ${execution.flow_name || 'Flow'} (${execution.id})`
    );

    try {
      const notification = new Notification('Flow Execution Started', {
        body: `${execution.flow_name || 'Flow'} is now running`,
        icon: '/images/logos/preloop_logo_dark.svg',
        tag: `execution-${execution.id}`,
      });

      notification.onclick = () => {
        window.focus();
        Router.go(`/console/flows/executions/${execution.id}`);
        notification.close();
      };

      // Auto-close after 10 seconds
      setTimeout(() => notification.close(), 10000);
    } catch (error) {
      console.error('Failed to show execution notification:', error);
    }
  }

  /**
   * Show desktop notification when a flow execution finishes.
   */
  private showExecutionFinishedNotification(
    execution: FlowExecution,
    status: string
  ): void {
    if (!('Notification' in window) || Notification.permission !== 'granted') {
      debugLog(
        `[Notification] Cannot show finished notification (permission: ${'Notification' in window ? Notification.permission : 'unsupported'})`
      );
      return;
    }

    debugLog(
      `[Notification] Showing finished notification for ${execution.flow_name || 'Flow'} (${execution.id}) — status: ${status}`
    );

    // Build notification based on final status
    const succeeded = status === 'SUCCEEDED';
    const title = succeeded
      ? 'Flow Execution Succeeded'
      : 'Flow Execution Failed';
    const body = `${execution.flow_name || 'Flow'} ${succeeded ? 'completed successfully' : `finished with status: ${status}`}`;

    try {
      const notification = new Notification(title, {
        body,
        icon: '/images/logos/preloop_logo_dark.svg',
        tag: `execution-done-${execution.id}`,
      });

      notification.onclick = () => {
        window.focus();
        Router.go(`/console/flows/executions/${execution.id}`);
        notification.close();
      };

      // Auto-close after 10 seconds
      setTimeout(() => notification.close(), 10000);
    } catch (error) {
      console.error('Failed to show execution finished notification:', error);
    }
  }

  /**
   * Show desktop notification when an approval is requested.
   */
  private async showApprovalNotification(
    approval: ApprovalRequest
  ): Promise<void> {
    if (!('Notification' in window) || Notification.permission !== 'granted') {
      return;
    }

    // Prevent duplicate notifications for the same approval
    if (this.shownApprovalNotifications.has(approval.id)) {
      return;
    }

    const scope = this.inboxScope;
    const generation = this.runnerNoticeGeneration;
    const record = async (action: 'claim' | 'sent' | 'failed') => {
      try {
        const response = await api.fetchWithAuth(
          `${REST_API_PREFIX}/approval-requests/${encodeURIComponent(approval.id)}/desktop-delivery?action=${action}`,
          { method: 'POST' }
        );
        return response.ok && (await response.json()) === true;
      } catch {
        return false;
      }
    };
    if (
      !(await record('claim')) ||
      !this.isConnected ||
      scope !== this.inboxScope ||
      generation !== this.runnerNoticeGeneration ||
      this.resolvedApprovals.has(approval.id)
    )
      return;
    try {
      const question = isApprovalQuestion(approval);
      const body = question
        ? this.questionPrompt(approval)
        : approval.agent_reasoning
          ? `${approvalRequesterName(approval)}: ${callLabel(approval)}: ${visibleLine(approval.agent_reasoning.substring(0, 100))}${approval.agent_reasoning.length > 100 ? '...' : ''}`
          : `${approvalRequesterName(approval)} requests approval for ${callLabel(approval)}`;

      const notification = new Notification(
        question ? 'Agent question' : 'Approval Required',
        {
          body,
          icon: '/images/logos/preloop_logo_dark.svg',
          tag: `approval-${approval.id}`,
          requireInteraction: true, // Stay until dismissed
        }
      );

      this.shownApprovalNotifications.set(approval.id, notification);
      void record('sent');
      notification.onclick = () => {
        window.focus();
        Router.go(approvalDetailUrl(approval));
        notification.close();
      };
    } catch (error) {
      void record('failed');
      console.error('Failed to show approval notification:', error);
    }
  }

  /**
   * Show desktop notification when an approval is resolved.
   */
  private showApprovalResolvedNotification(
    approvalId: string,
    toolName: string,
    eventType: string
  ): void {
    if (!('Notification' in window) || Notification.permission !== 'granted') {
      return;
    }

    const statusMap: Record<string, { title: string; emoji: string }> = {
      approval_approved: { title: 'Approved', emoji: '✅' },
      approval_declined: { title: 'Denied', emoji: '❌' },
      approval_expired: { title: 'Not answered', emoji: '⏰' },
      approval_cancelled: { title: 'Cancelled', emoji: '🚫' },
    };

    const status = statusMap[eventType] || { title: 'Resolved', emoji: '📋' };

    try {
      const notification = new Notification(
        `${status.emoji} Approval ${status.title}`,
        {
          body: `${visibleLine(toolName)} was ${status.title.toLowerCase()}`,
          icon: '/images/logos/preloop_logo_dark.svg',
          tag: `approval-resolved-${approvalId}`,
        }
      );

      notification.onclick = () => {
        window.focus();
        notification.close();
      };

      this.resolvedNotifications.add(notification);
      setTimeout(() => {
        if (this.resolvedNotifications.delete(notification))
          notification.close();
      }, 8000);
    } catch (error) {
      console.error('Failed to show approval resolved notification:', error);
    }
  }

  @state() private serverVersion = '';
  /** Installed release (an edition's own version), for display only. */
  @state() private productVersion = '';
  private phone = window.matchMedia('(max-width: 767px)');
  private redraw = (): void => this.requestUpdate();

  async fetchUserDetails(): Promise<void> {
    const version = ++this.userRequestVersion;
    const token = localStorage.getItem('accessToken');
    if (!token) {
      this._user = null;
      return;
    }
    try {
      const user = await api.getUserProfile();
      if (
        version === this.userRequestVersion &&
        this.isConnected &&
        localStorage.getItem('accessToken') === token
      ) {
        this._user = user;
      }
    } catch (error) {
      if (version === this.userRequestVersion && this.isConnected) {
        console.error('Failed to fetch user details', error);
      }
    }
  }

  async signOut() {
    await api.signOut();
  }

  private isUnexpiredPendingApproval(approval: ApprovalRequest): boolean {
    if (approval.status !== 'pending') {
      return false;
    }
    if (!approval.expires_at) {
      return true;
    }
    return parseUTCDate(approval.expires_at).getTime() > Date.now();
  }

  private navigateToExecution(executionId: string) {
    Router.go(`/console/flows/executions/${executionId}`);
  }

  private renderExecutionsSection() {
    if (this._runningExecutions.length === 0) return '';

    return html`
      <div class="notification-section">
        <div class="section-header">
          <div class="section-title">
            <sl-icon name="activity"></sl-icon>
            ${this.newFrame ? 'Active runs' : 'Active executions'}
            <span class="section-count"
              >(${this._runningExecutions.length})</span
            >
          </div>
          <!-- A real href: focusable, and the router intercepts it. -->
          <a
            class="section-link"
            href=${this.newFrame ? '/console/runs' : '/console/flows/executions'}
            >View all</a
          >
        </div>
        <div class="execution-list">
          ${this._runningExecutions.slice(0, 10).map(
            (exec) => html`
              <div
                class="execution-item"
                role="link"
                tabindex="0"
                data-href="/console/flows/executions/${exec.id}"
                @click=${() => this.navigateToExecution(exec.id)}
                @keydown=${(event: KeyboardEvent) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    this.navigateToExecution(exec.id);
                  }
                }}
              >
                <div class="execution-name">
                  ${exec.flow_name || 'Flow Execution'}
                </div>
                <div class="execution-time">
                  <sl-badge variant="warning">${exec.status}</sl-badge>
                  • ${formatRelativeTime(exec.start_time)}
                </div>
              </div>
            `
          )}
        </div>
      </div>
    `;
  }

  private reviewSummary(shown: number): unknown {
    const cache = currentConsoleSession()?.cache;
    const totals = cache ? routedInboxBadge(cache) : this.reviewCounts;
    const unknown = html`<p class="no-items">
      Open Inbox to check all waiting items.
    </p>`;
    if (
      !totals ||
      totals.scope !== (this.countScope || this.inboxScope) ||
      !Number.isSafeInteger(totals.waiting) ||
      totals.waiting < 0
    )
      return unknown;
    const { waiting, partial, next_expiry } = totals;
    if (next_expiry && !(Date.parse(next_expiry) > Date.now())) return unknown;
    const reviews = policyPreview(cache);
    const policy = reviews?.failed
      ? 'Could not check rule reviews.'
      : reviews?.first
        ? policyReviewLabel(reviews) + ' waiting.'
        : '';
    const split = inboxBreakdown(cache, this.reviewCounts);
    if (partial || !split || split.decisions < shown) {
      const known =
        partial && waiting
          ? `At least ${waiting.toLocaleString()} item${waiting === 1 ? '' : 's'} waiting.`
          : '';
      return html`<p class="no-items">
        ${[known, policy, 'Open Inbox to check all items.'].filter(Boolean).join(' ')}
      </p>`;
    }
    const { decisions: count, others: other } = split;
    const decisions =
      count === 0
        ? policy
          ? ''
          : 'No approvals to decide.'
        : count > shown
          ? `${count.toLocaleString()} approval${count === 1 ? '' : 's'} waiting in Inbox.`
          : '';
    const rest = other
      ? `${other.toLocaleString()} other item${other === 1 ? '' : 's'} waiting.`
      : '';
    if (!decisions && !rest && !policy) return nothing;
    return html`<p class="no-items">
      ${[decisions, rest, policy].filter(Boolean).join(' ')}
    </p>`;
  }

  private renderApprovalsSection() {
    const pending = this.unexpiredPendingApprovals();
    if (pending.length === 0) return '';

    return html`
      <div class="notification-section">
        <div class="section-header">
          <div class="section-title">
            <sl-icon name="shield-check"></sl-icon>
            ${
              this.newFrame
                ? 'Waiting decisions'
                : html`Pending requests
                    <span class="section-count">(${pending.length})</span>`
            }
          </div>
          <a
            class="section-link"
            href=${this.newFrame ? '/console/inbox/approvals' : '/console/approvals'}
            >View all</a
          >
        </div>
        <div class="approval-list">
          ${pending.slice(0, 10).map(
            (approval) => html`
              <!--
                The row holds its own Approve and Deny buttons, so it
                cannot be a role="link" itself (a link's children are
                presentational, which would hide the buttons from a screen
                reader). The tool name is the keyboard way in instead; the
                rest of the row stays a mouse convenience.
              -->
              <div
                class="approval-item"
                @click=${(event: Event) => {
                  if ((event.target as Element | null)?.closest?.('a')) return;
                  Router.go(approvalDetailUrl(approval));
                }}
              >
                <a class="approval-name" href=${approvalDetailUrl(approval)}
                  >${isApprovalQuestion(approval) ? this.questionPrompt(approval) : callLabel(approval)}</a
                >
                <div class="approval-time">
                  ${approvalRequesterName(approval)} •
                  ${formatRelativeTime(approval.requested_at)}
                  ${
                    isAbandoned(approval)
                      ? ` • ${NO_LONGER_WAITING}`
                      : approval.expires_at
                        ? html` • Expires
                          ${formatFutureRelativeTime(approval.expires_at)}`
                        : ''
                  }
                </div>
                <div class="approval-actions">
                  ${this.renderApprovalActions(approval)}
                </div>
              </div>
            `
          )}
        </div>
      </div>
    `;
  }

  private questionPrompt(approval: ApprovalRequest): string {
    const prompt = approval.question ?? approval.tool_args?.question;
    return typeof prompt === 'string' && prompt.trim()
      ? visibleText(prompt)
      : 'Agent question';
  }

  private renderApprovalActions(approval: ApprovalRequest) {
    if (this.newFrame && !this.canDecide)
      return html`<a href=${approvalDetailUrl(approval)}>View request</a>`;
    if (hasExternalDecision(approval) || requestNeedsForm(approval)) {
      return html`<a href=${approvalDetailUrl(approval)}
        >${isApprovalQuestion(approval) ? 'Answer' : 'Open request'}</a
      >`;
    }
    if (isApprovalQuestion(approval)) {
      const rawOptions =
        approval.question_options ?? approval.tool_args?.options;
      const options: string[] = Array.isArray(rawOptions)
        ? rawOptions.filter(
            (option): option is string => typeof option === 'string'
          )
        : [];
      const allowFreeText =
        approval.allow_free_text ?? approval.tool_args?.allow_free_text;
      const needsPage =
        options.length > 4 || options.length === 0 || allowFreeText !== false;
      return html`
        ${
          options.length <= 4
            ? options.map(
                (option) => html`
                  <sl-button
                    size="small"
                    ?disabled=${this._processingApproval !== null}
                    @click=${(event: Event) => this.handleApprove(approval.id, event, option)}
                    >${visibleText(option)}</sl-button
                  >
                `
              )
            : nothing
        }
        ${options.length > 4 ? html`<span>${visibleText(options.join(' · '))}</span>` : nothing}
        ${
          needsPage
            ? html`<a href=${approvalDetailUrl(approval)}>Answer</a>`
            : nothing
        }
      `;
    }
    if (hasChangedArguments(approval))
      return html`<a href=${approvalDetailUrl(approval)}>Review changes</a>`;
    return html`
      ${
        approval.require_reason
          ? html`<a href=${approvalDetailUrl(approval)}>Review</a>`
          : html`<sl-button
              size="small"
              variant="success"
              ?loading=${this._processingApproval === approval.id}
              ?disabled=${this._processingApproval !== null}
              @click=${(e: Event) => this.handleApprove(approval.id, e)}
            >
              <sl-icon slot="prefix" name="check-lg"></sl-icon>
              Approve
            </sl-button>`
      }
      <sl-button
        size="small"
        variant="danger"
        ?loading=${this._processingApproval === approval.id}
        ?disabled=${this._processingApproval !== null}
        @click=${(e: Event) => this.handleDecline(approval.id, e)}
      >
        <sl-icon slot="prefix" name="x-lg"></sl-icon>
        Deny
      </sl-button>
    `;
  }

  private showNotificationPage(page: number): void {
    this.notificationPage = page;
    this.renderRoot.querySelector('.notification-list')?.scrollTo(0, 0);
  }

  private renderNotificationsSection() {
    const unreadNotifications = this._userNotifications.filter((n) => !n.read);
    if (this._userNotifications.length === 0) return '';
    // Session events have no history endpoint. Page them locally so every
    // counted row remains reachable without mounting the entire session.
    const size = ConsoleHeader.NOTICE_PAGE_SIZE;
    const pages = Math.ceil(this._userNotifications.length / size);
    const page = Math.min(this.notificationPage, pages - 1);
    const start = page * size;
    const notices = this._userNotifications.slice(start, start + size);

    return html`
      <div class="notification-section">
        <div class="section-header">
          <div class="section-title">
            <sl-icon name="bell"></sl-icon>
            Notifications
            ${
              unreadNotifications.length > 0
                ? html`<span class="section-count"
                    >(${unreadNotifications.length} unread)</span
                  >`
                : ''
            }
          </div>
        </div>
        <div class="notification-list">
          ${notices.map(
            (notification) => html`
              <!--
                A row without an href still does something when it is
                clicked: it marks itself read. That is a button, not
                presentation, and it stays focusable so the keyboard can
                reach it too.
              -->
              <div
                class="notification-item ${notification.read ? '' : 'unread'}"
                role=${notification.href ? 'link' : 'button'}
                tabindex="0"
                data-href=${notification.href ?? ''}
                @click=${() => this.handleNotificationClick(notification)}
                @keydown=${(event: KeyboardEvent) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    this.handleNotificationClick(notification);
                  }
                }}
              >
                <div class="notification-title">
                  <sl-icon
                    name=${this.getNotificationIcon(notification.type)}
                  ></sl-icon>
                  ${notification.title}
                </div>
                <div class="notification-time">
                  ${notification.message} ${notification.message ? ' • ' : ''}
                  ${formatRelativeTime(notification.created_at)}
                </div>
              </div>
            `
          )}
        </div>
        ${
          pages > 1
            ? html`<div class="notice-pages">
                <sl-button
                  size="small"
                  ?disabled=${page === 0}
                  @click=${() => this.showNotificationPage(page - 1)}
                  >Newer</sl-button
                >
                <span role="status">Page ${page + 1} of ${pages}</span>
                <sl-button
                  size="small"
                  ?disabled=${page === pages - 1}
                  @click=${() => this.showNotificationPage(page + 1)}
                  >Older</sl-button
                >
              </div>`
            : nothing
        }
      </div>
    `;
  }

  private getNotificationIcon(type: PersonalNotice['type']): string {
    const iconMap: Record<PersonalNotice['type'], string> = {
      team_added: 'people',
      team_removed: 'people',
      policy_added: 'file-earmark-text',
      policy_removed: 'file-earmark-text',
      role_changed: 'person-badge',
      system: 'info-circle',
    };
    return iconMap[type] || 'bell';
  }

  private renderEmptyState() {
    return html`
      <div class="empty-state" role="status">
        <sl-icon name="bell-slash"></sl-icon>
        <div>No new notifications this session</div>
      </div>
    `;
  }

  @state() private cloudSupport = false;

  private renderHelpMenu() {
    let brand;
    try {
      brand = getBrandConfig();
    } catch {
      return nothing;
    }
    const links = [
      ['Documentation', brand.docs_url],
      ["What's new", releaseBlogUrl(brand.changelog_url, this.serverVersion)],
      ['Report an issue', brand.report_issue_url],
    ];
    return html`<sl-dropdown
      class="help-menu"
      distance="8"
      placement="bottom-end"
    >
      <sl-icon-button
        slot="trigger"
        name="question-circle"
        label="Help"
      ></sl-icon-button>
      <sl-menu
        aria-label="Help"
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          if (event.detail.item.value === 'cloud-support') {
            window.dispatchEvent(new Event('preloop-open-support'));
            return;
          }
          window.open(event.detail.item.value, '_blank', 'noopener');
        }}
      >
        ${this.cloudSupport ? html`<sl-menu-item value="cloud-support">Ask Preloop support</sl-menu-item>` : nothing}
        ${links
          .filter(([, url]) => url)
          .map(
            ([label, url]) =>
              html`<sl-menu-item value=${url!}>
                <a
                  href=${url!}
                  target="_blank"
                  rel="noopener"
                  tabindex="-1"
                  @click=${(event: Event) => event.preventDefault()}
                  >${label}</a
                >
              </sl-menu-item>`
          )}
        <sl-divider></sl-divider>
        <div class="dropdown-footer">
          ${brand.name}
          ${this.productVersion ? `v${this.productVersion}` : 'version unavailable'}
        </div>
      </sl-menu>
    </sl-dropdown>`;
  }

  /**
   * Help in the new frame's person menu: the same links as the bar's menu. A
   * phone has no room beside the menu, so there the links stand in the menu.
   */
  private renderPersonHelp() {
    if (!hasBrandConfig()) return nothing;
    const brand = getBrandConfig();
    const links = personHelpLinks(this.serverVersion, this.cloudSupport);
    const version = html`<div
      class="dropdown-footer"
      data-testid="person-help-version"
    >
      ${brand.name}
      ${this.productVersion ? `v${this.productVersion}` : 'version unavailable'}
    </div>`;
    if (this.phone.matches)
      return html`<sl-divider></sl-divider> ${links.map(
          ([label, url]) =>
            html`<sl-menu-item data-help @click=${() => openPersonHelp(url)}
              >${label}</sl-menu-item
            >`
        )}
        ${version}`;
    return html`<sl-menu-item data-testid="person-help">
      <sl-icon name="question-circle" slot="prefix"></sl-icon>
      Help
      <sl-menu
        slot="submenu"
        aria-label="Help"
        @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
          event.stopPropagation();
          openPersonHelp(event.detail.item.value);
        }}
      >
        ${links.map(
          ([label, url]) =>
            html`<sl-menu-item value=${url}>${label}</sl-menu-item>`
        )}
        ${links.length ? html`<sl-divider></sl-divider>` : nothing} ${version}
      </sl-menu>
    </sl-menu-item>`;
  }

  render() {
    const pending = this.unexpiredPendingApprovals().length;
    const attention = this.liveAttentionSummary();
    const attentionCount = attention?.total ?? pending;
    const bellCount = this.personalNotices.unread;
    const label = [
      'Notifications',
      bellCount && `${bellCount} unread`,
      pending && `${pending} pending`,
      this._runningExecutions.length &&
        `${this._runningExecutions.length} active runs`,
    ]
      .filter(Boolean)
      .join(', ');
    const checks = {
      ...(this.newFrame &&
        this.reviewing && { 'Inbox count': this.countCheck }),
      approvals: this.approvalsCheck,
      'active runs': this.runsCheck,
      [this.runnerNoticesEnabled
        ? 'runner notifications'
        : 'notification settings']: this.noticesCheck,
    };
    const failed = Object.entries(checks)
      .filter(([, state]) => state === 'failed')
      .map(([name]) => name);
    const checking = Object.values(checks).includes('checking');
    const hasContent =
      this._runningExecutions.length > 0 ||
      pending > 0 ||
      this._userNotifications.length > 0;

    return html`
      <div class="header-container">
        <div class="nav-toggle">
          <slot name="nav-toggle"></slot>
        </div>
        <div class="user-menu">
          <!-- The account switcher, when the deployment reports the
               multi_account capability (the console shell fills it). -->
          <slot name="account-switcher"></slot>
          <slot name="find"></slot>
          <span class="grow"></span>
          ${this.newFrame ? html`<live-notice></live-notice>` : nothing}
          ${this.newFrame ? html`<slot name="agent"></slot>` : nothing}
          <slot name="add"></slot>
          <!-- Open talk windows, left of the bell: they belong to the
               operator's current work, not to the notification history. -->
          <talking-indicator></talking-indicator>

          <!-- The new frame's bar is account, Find, Add and person: Inbox
               carries the waiting count and Help lives in the person menu. -->
          ${this.newFrame ? nothing : this.renderHelpMenu()}
          ${
            !this.newFrame && attentionCount > 0
              ? html`<a
                  class="attention-link"
                  href="/console/attention"
                  title=${formatAttentionSummary(attention) || 'Pending approvals'}
                >
                  Attention
                  <span class="attention-count">${attentionCount}</span>
                </a>`
              : nothing
          }
          <!-- Notification Center -->
          ${
            this.newFrame
              ? nothing
              : html`<sl-dropdown
                  distance="8"
                  placement="bottom-end"
                  @sl-show=${this.openBell}
                >
                  <div
                    slot="trigger"
                    class="notification-button"
                    @click=${() => this.requestNotificationPermission()}
                  >
                    <sl-icon-button name="bell" label=${label}></sl-icon-button>
                    ${
                      bellCount > 0
                        ? html`<span
                            aria-hidden="true"
                            class="notification-badge"
                            >${bellCount > 99 ? '99+' : bellCount}</span
                          >`
                        : ''
                    }
                  </div>
                  <div class="notification-dropdown">
                    ${checking ? html`<div class="bell-status" role="status"><sl-spinner></sl-spinner>Checking notifications…</div>` : nothing}
                    ${
                      failed.length
                        ? html`<div class="bell-status" role="alert">
                            Could not check ${failed.join(', ')}.
                            <sl-button size="small" @click=${this.retryChecks}
                              >Retry</sl-button
                            >
                          </div>`
                        : nothing
                    }
                    ${
                      hasContent
                        ? html`
                            ${this.renderNotificationsSection()}
                            ${this.renderApprovalsSection()}
                            ${this.renderExecutionsSection()}
                          `
                        : checking || failed.length
                          ? nothing
                          : this.renderEmptyState()
                    }
                    <div class="dropdown-footer">
                      <a href="/console/attention"
                        >Everything needing attention →</a
                      >
                    </div>
                  </div>
                </sl-dropdown>`
          }

          <!-- User Menu -->
          <sl-dropdown distance="8">
            <button
              slot="trigger"
              class="user-menu-trigger"
              type="button"
              aria-label=${this.newFrame ? `Person menu${bellCount ? `, ${noticeWords(bellCount)}` : ''}` : 'User Menu'}
            >
              ${
                // The Inbox and Review Inbox in this menu list them.
                this.newFrame && bellCount
                  ? html`<span aria-hidden="true" class="notification-badge"
                      >${bellCount > 99 ? '99+' : bellCount}</span
                    >`
                  : nothing
              }
              <user-avatar
                .image=${this._user?.avatar_url || ''}
                .label=${memberName(this._user) || ''}
                .seed=${this._user?.username || ''}
                .size=${this.newFrame ? 28 : 32}
              ></user-avatar>
            </button>
            <sl-menu class="person-menu">
              <div class="theme-switcher-container">
                <theme-switcher></theme-switcher>
              </div>
              <sl-divider></sl-divider>

              <div class="user-info">
                <user-avatar
                  .image=${this._user?.avatar_url || ''}
                  .label=${memberName(this._user) || ''}
                  .seed=${this._user?.username || ''}
                  .size=${40}
                  style="margin-right: 0.5rem"
                ></user-avatar>
                <div class="user-name">${memberName(this._user)}</div>
                <div class="user-email">${this._user?.email}</div>
              </div>
              <sl-divider></sl-divider>
              <sl-menu-item
                @click=${() => Router.go('/console/settings/profile')}
              >
                <sl-icon name="person-circle" slot="prefix"></sl-icon>
                Profile
              </sl-menu-item>
              <sl-menu-item
                @click=${() => Router.go('/console/settings/security')}
              >
                <sl-icon name="lock" slot="prefix"></sl-icon>
                Security
              </sl-menu-item>
              <sl-menu-item
                @click=${() =>
                  Router.go('/console/settings/notification-preferences')}
              >
                <sl-icon name="bell" slot="prefix"></sl-icon>
                ${this.newFrame ? 'Notifications' : 'Notification preferences'}
              </sl-menu-item>
              ${
                this.offersReview
                  ? html` <sl-menu-item
                      aria-keyshortcuts="Alt+I"
                      @click=${() => this.openReview()}
                    >
                      <sl-icon name="inbox" slot="prefix"></sl-icon>
                      Review Inbox
                      ${bellCount ? html`<span class="notice-words">${noticeWords(bellCount)}</span>` : nothing}
                      <span slot="suffix">Alt+I</span>
                    </sl-menu-item>`
                  : nothing
              }
              ${this.newFrame ? this.renderPersonHelp() : nothing}
              <sl-divider></sl-divider>
              <console-frame-switch
                data-testid="console-frame-switch"
              ></console-frame-switch>
              <sl-menu-item @click=${this.signOut}>
                <sl-icon name="box-arrow-right" slot="prefix"></sl-icon>
                Sign out
              </sl-menu-item>
            </sl-menu>
          </sl-dropdown>
        </div>
      </div>
      ${
        this.offersReview && this.reviewing
          ? html`<sl-dialog
              label="Review Inbox"
              @sl-after-hide=${this.dismissReview}
            >
              ${checking ? html`<div class="bell-status" role="status">Checking Inbox…</div>` : nothing}
              ${
                failed.length
                  ? html`<div class="bell-status" role="alert">
                      Could not check ${failed.join(', ')}.
                      <sl-button size="small" @click=${this.retryChecks}
                        >Retry</sl-button
                      >
                    </div>`
                  : nothing
              }
              ${this.renderApprovalsSection()}
              ${this.renderNotificationsSection()}
              ${this.renderExecutionsSection()}
              ${!checking && !failed.length ? this.reviewSummary(pending) : nothing}
              <a slot="footer" class="section-link" href="/console/inbox"
                >Open Inbox →</a
              >
            </sl-dialog>`
          : nothing
      }
    `;
  }
}
