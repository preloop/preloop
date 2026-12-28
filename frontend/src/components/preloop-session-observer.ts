import { FollowLatest } from '../controllers/follow-latest';
import { ActivityRefresh } from '../utils/activity-refresh';
import { consoleHref } from '../console-route-aliases';
import { Router } from '../router';
import { sessionSearchPath } from '../utils/session-search-context';
import {
  paneClosesActivity,
  terminalSessionChip,
} from '../utils/terminal-location';
import './session-resume-info';
import { formatCount, formatCountExact } from '../utils/count-format';
import { measureSession } from '../utils/session-timing';
import { randomUuid } from '../utils/random-uuid';
import {
  formatRelativeTime,
  formatAbsoluteTime,
  parseUTCDate,
} from '../utils/date';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/button-group/button-group.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import './desktop-view';
import {
  type DesktopEndpoint,
  canTakeDesktopControl,
  listOnlineDesktopEndpoints,
} from '../desktop-api';
import {
  applyRuntimeSessionOptimization,
  createBudgetPolicy,
  getAccountAgent,
  getRuntimeSessionControl,
  getAccountRuntimeSessionActivityTimeline,
  listRuntimeSessionArtifacts,
  getAccountRuntimeSessionDetail,
  getAccountRuntimeSessions,
  findRuntimeSessions,
  getAIModels,
  getAIModelRuntimeSessions,
  getApiKeyGatewayUsageSummary,
  getRuntimeSessionGatewayEventDetail,
  getRuntimeSessionGatewayEvents,
  getRuntimeSessionOptimizationJob,
  getRuntimeSessionRequests,
  getSimilarSessions,
  getUserProfile,
  listApprovalRequests,
  listRuntimeSessionOptimizationActions,
  optimizeRuntimeSession,
  submitRuntimeSessionOptimizationJob,
  summarizeRuntimeSessionGatewayEvent,
} from '../api';
import type {
  AIModel,
  FlowGatewayEvent,
  ManagedAgentSummary,
  RuntimeSessionInteractionSummary,
  RuntimeSessionOptimizationAppliedAction,
  RuntimeSessionOptimizationResponse,
  RuntimeSessionActivityItem,
  RuntimeSessionArtifactDescriptor,
  RuntimeSessionCacheSummary,
  SubscriptionUsageSummary,
  RuntimeSessionRequestItem,
  RuntimeSessionSummary,
  SimilarSessionsResponse,
} from '../types';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../services/unified-websocket-manager';
import { requestsHoldingAgentUp } from '../utils/approvals';
import {
  isHistoryUnavailable,
  requestHistoryUpgrade,
} from '../utils/history-window';
import type {
  ObservedSession,
  SessionObserverFeatures,
  SessionObserverScope,
  SessionReplayMode,
} from '../utils/session-observer';
import { SessionCostAccess } from '../controllers/session-cost-access';
import { agentStateChip, turnInfoFromSession } from '../utils/agent-status';
import {
  formatCost,
  formatNumber,
  normalizeObservedSessions,
  sessionCostWithheld,
  withoutSessionCost,
  withoutCostMetadata,
  WITHHELD_SESSION_COST,
} from '../utils/session-observer';
import type { RuntimeSessionActionResource } from '../actions/runtime-session-actions';
import {
  isSessionEnded as isRuntimeSessionEnded,
  runtimeSessionActions,
} from '../actions/runtime-session-actions';
import { showToast } from './confirm-dialog';
import { confirmEndSession, confirmStopRunner } from './session-end';
import { reducedMotionStyles } from '../styles/reduced-motion';
import './session-chat-view';
import './runner-session-controls';
import type { RunnerSessionControls } from './runner-session-controls';
import './talk-button';
import { getAgentControlState } from '../utils/agent-control';
import { hasPermission } from '../permissions';
import { talkRoutePath } from '../utils/talk-window';
import './session-list-panel';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import consoleStyles from '../styles/console-styles.css?inline';
import './session-replay-panel';
import './session-request-timeline';
import { runtimeFromSourceType } from '../utils/session-turns';
import './similar-sessions-panel';
import './browser-step-strip';
import './session-recording-player';
import type { SessionRecordingPlayer } from './session-recording-player';
import type {
  AccountRuntimeSessionDetailResponse,
  RecordingSync,
  MediaSyncResponse,
} from '../types';
import { getRuntimeSessionMediaSync } from '../api';
import './artifact-image-viewer';
import './session-artifact-summary';
import {
  getSessionSummarySetting,
  SESSION_SUMMARIES_HREF,
  summariesOffClause,
  type SessionSummarySetting,
} from '../session-summary-api';
import {
  artifactKindGroup,
  artifactRowMetadata,
  artifactView,
  browserStepKey,
  browserStepViewerImages,
  isArtifactRow,
  sortBrowserSteps,
  type ArtifactKindGroup,
} from '../utils/session-artifacts';
import { consoleDialogStyles } from '../styles/console-dialog';
import { isUuid, sessionExportHref } from '../utils/records-format';

function withoutEventCost(event: FlowGatewayEvent): FlowGatewayEvent {
  return { ...event, payload: withoutCostMetadata(event.payload) };
}

type SessionInput = RuntimeSessionSummary | Record<string, unknown>;
type EventPageState = {
  nextOffset: number | null;
  total: number | null;
  hasMore: boolean;
};

/** Smallest height of the full-layout panel (the Sessions page). */
const FULL_LAYOUT_MIN_HEIGHT_PX = 560;
const MIN_LIST_WIDTH_PX = 340;
const MAX_LIST_WIDTH_PX = 440;
const LIST_WIDTH_STEP_PX = 10;
const clampListWidth = (width: number) =>
  Math.max(MIN_LIST_WIDTH_PX, Math.min(MAX_LIST_WIDTH_PX, Math.round(width)));
/** App header plus the page padding above and below the panel. */
const FULL_LAYOUT_CHROME_PX = 120;
const EVENT_PAGE_SIZE = 25;
// The conversation pane reads the last 20 turns first; older turns come in
// through "Load earlier". The window caps how much of the replayed history
// the oldest event on a page may carry: on a 402-call session the unbounded
// page was 2.7 MB of JSON (#1689).
const TURN_PAGE_SIZE = 20;
const TURN_HISTORY_WINDOW = 40;
const REPLAY_METADATA_LIMIT = 5000;

// Sidebar collapse/expand animation duration. Must match the CSS transition
// below: the collapse completion (DOM swap to the picker bar) is driven by a
// timeout of this length rather than transitionend, which is unreliable when
// the tab is backgrounded or the transition is interrupted.
const SIDEBAR_ANIMATION_MS = 250;

// First-use hint for the Optimize tab: rendered once per user (same
// localStorage mechanism as dashboard_welcome_dismissed) until the drawer is
// opened or the hint is dismissed.
const OPTIMIZE_HINT_DISMISSED_KEY = 'optimize_hint_dismissed';

/** Read the Optimize hint dismiss flag; never throw if storage is unavailable. */
function readOptimizeHintDismissed(): boolean {
  try {
    return localStorage.getItem(OPTIMIZE_HINT_DISMISSED_KEY) === 'true';
  } catch {
    return false;
  }
}

// Async optimization analysis jobs: submit-then-poll cadence and the
// per-session sessionStorage key used to resume an in-flight job after a
// reload instead of showing the trigger button again.
const OPTIMIZE_JOB_POLL_INTERVAL_MS = 2500;
const OPTIMIZE_JOB_STORAGE_PREFIX = 'preloop_optimize_job_';

type OptimizationJobRequestOptions = {
  regenerate?: boolean;
  modelId?: string | null;
  eventIds?: string[];
  sourceKinds?: string[];
  fromIndex?: number;
  toIndex?: number;
};

/** Read the persisted active job id for a session; never throw. */
function readStoredOptimizationJobId(sessionId: string): string | null {
  try {
    return sessionStorage.getItem(`${OPTIMIZE_JOB_STORAGE_PREFIX}${sessionId}`);
  } catch {
    return null;
  }
}

/** Persist the active job id for a session; never throw. */
function storeOptimizationJobId(sessionId: string, jobId: string): void {
  try {
    sessionStorage.setItem(`${OPTIMIZE_JOB_STORAGE_PREFIX}${sessionId}`, jobId);
  } catch {
    // Privacy modes / missing storage: reload-resume simply won't apply.
  }
}

/** Drop the persisted job id for a session; never throw. */
function clearStoredOptimizationJobId(sessionId: string): void {
  try {
    sessionStorage.removeItem(`${OPTIMIZE_JOB_STORAGE_PREFIX}${sessionId}`);
  } catch {
    // Nothing to clean up when storage is unavailable.
  }
}

/** How often a selected session's desktop endpoint is looked up again. */
export const DESKTOP_RECHECK_MS = 30_000;

const DEFAULT_FEATURES: Required<SessionObserverFeatures> = {
  summaries: true,
  optimization: false,
  auditLinks: true,
  liveFollow: true,
  replayModes: true,
  rawPayloads: true,
  endSession: false,
  similarSessions: false,
  liveDesktop: false,
  syncedRecordingPlayer: true,
};

/** A session read that the page started before this reader was mounted. */
export interface EarlyDetail {
  id: string;
  read: Promise<AccountRuntimeSessionDetailResponse>;
}

@customElement('preloop-session-observer')
export class PreloopSessionObserver extends LitElement {
  @property({ type: String })
  scope: SessionObserverScope = 'account';

  @property({ type: String })
  scopeId = '';

  @property({ type: Array })
  sessions: SessionInput[] | null = null;

  @property({ type: Boolean })
  hideSidebar = false;

  /** The host may have received a refusal independently of this page. */
  @property({ type: Boolean }) hideCost = false;
  private readonly sessionCosts = new SessionCostAccess(this);
  private listRequest = 0;
  @state() private costRefused = false;

  private get restricted(): boolean {
    return (
      this.hideCost ||
      (this.scope === 'managed_agent' && !!this.talkAgent?.cost_withheld) ||
      this.costRefused ||
      !this.sessionCosts.allowed
    );
  }

  private get hideActiveCost(): boolean {
    return this.restricted || sessionCostWithheld(this.activeSession?.raw);
  }

  /**
   * Hides the sidebar's own search field.
   *
   * A host that already offers a search box (the Sessions page bar) would
   * otherwise show two of them on one screen, one filtering the request and
   * one filtering what came back.
   */
  @property({ type: Boolean })
  hideListSearch = false;

  /**
   * Embedded observers can open the first session automatically. The
   * account browser waits for an explicit selection.
   */
  @property({ type: Boolean })
  autoSelect = true;

  @property({ type: String })
  layout: 'full' | 'embedded' = 'embedded';

  /** Preserve API ranking when the host owns sorting and pagination. */
  @property({ type: Boolean })
  serverOrdered = false;

  /** Let a host with list/detail routes choose a single pane at any width. */
  @property({ type: Boolean })
  listDetail = false;

  /** The page's URL selects the detail pane. */
  @property({ type: Boolean })
  showDetail = false;

  @property({ type: String })
  defaultReplayMode: SessionReplayMode = 'timeline';

  @property({ type: Object })
  features: SessionObserverFeatures = {};

  @property({ type: String })
  selectedSessionId: string | null = null;

  // Deep-linkable replay mode: when the host view owns the URL (e.g. the
  // runtime sessions page), it opts in and the observer mirrors the active
  // mode into the "replay" query param so links land on the right tab.
  @property({ type: Boolean })
  syncModeToUrl = false;

  /**
   * Turn to open the transcript at, as the identifier the search corpus
   * publishes for a matching turn (the gateway interaction id).
   *
   * A search result that drops the reader at the top of a two hour session
   * has not answered their question, so the transcript scrolls to the turn
   * and flashes it once.
   */
  @property({ type: String })
  focusTurnId: string | null = null;

  /**
   * Artifact to land on (`?artifact=<id>`, a search hit): the timeline
   * scrolls to its row and highlights it once the session has loaded.
   */
  @property({ type: String })
  focusArtifactId: string | null = null;

  /** Optional override for the sidebar's no-sessions message. */
  @property({ type: String })
  emptyText = '';

  /**
   * The agent whose sessions these are, when the host view knows it.
   *
   * The widget is read-only by design: the Conversation tab shows what was
   * said, and typing happens in the talk window. Given the agent, the toolbar
   * can offer Talk about the session on screen; without it, the button would
   * have nothing to open, so it is simply not rendered.
   */
  @property({ attribute: false })
  talkAgent: ManagedAgentSummary | null = null;

  /**
   * Set by the session case, which owns the Live, Replay and Optimize tabs
   * and the URL. Live reads the conversation (Requests switches granularity
   * within it); the observer then hides its own mode buttons and Take over,
   * because the case docks the composer under the transcript.
   */
  @property({ type: String })
  caseMode: '' | 'live' | 'replay' | 'optimize' = '';

  /** Runner session ids a graceful stop was already requested for. */
  @state()
  private stoppingRunnerSessions: ReadonlySet<string> = new Set();

  @state()
  private observedSessions: ObservedSession[] = [];

  @state()
  private activeSessionId: string | null = null;

  /** Online desktop endpoint for the active session, if any (#870). */
  @state()
  private desktopEndpoint: DesktopEndpoint | null = null;

  /** Whether the live desktop side panel is open. */
  @state()
  private desktopPanelOpen = false;

  @state()
  private canControlDesktop = false;

  /** Bumped per lookup so a slow answer for another session is dropped. */
  private desktopLookup = 0;

  /**
   * Session the last lookup was for. Hosts pass `features` as a fresh object
   * literal on every render, so `changed.has('features')` alone would
   * re-query (and close the panel) on each parent update.
   */
  private desktopLookupKey: string | null = null;

  /** Timer re-asking whether the active session's endpoint is still online. */
  private desktopRecheck: number | null = null;

  // Collapsed session list: once a session is selected the list gives its
  // grid column to the transcript and shrinks into a compact picker bar.
  // The operator's browse-vs-inspect intent drives it: browsing wants the
  // list, inspecting wants the real estate. Manually re-expanding pins the
  // list open until the next selection.
  @state()
  private sidebarCollapsed = false;

  // Transitional state while the sidebar column animates shut or open. An
  // instant swap read as "magical" (the list just vanished), so the column
  // visibly shrinks/grows to teach where it went. null when at rest.
  @state()
  private sidebarAnimating: 'collapsing' | 'expanding' | null = null;

  @state()
  private loadedEvents: Record<string, FlowGatewayEvent[]> = {};

  @state()
  private loadedReplayMetadata: Record<string, FlowGatewayEvent[]> = {};

  @state()
  private loadedEventPages: Record<string, EventPageState> = {};

  @state()
  private loadedActivityPages: Record<
    string,
    {
      hasMore: boolean;
      nextBefore: string | null;
      hasNewer: boolean;
      nextAfter: string | null;
    }
  > = {};

  private rememberActivityPage(
    sessionId: string,
    page: {
      has_more?: boolean;
      next_before?: string | null;
      has_newer?: boolean;
      next_after?: string | null;
    },
    direction?: 'older' | 'newer'
  ): void {
    const previous = this.loadedActivityPages[sessionId];
    this.loadedActivityPages = {
      ...this.loadedActivityPages,
      [sessionId]: {
        hasMore:
          direction === 'newer'
            ? (previous?.hasMore ?? false)
            : (page.has_more ?? false),
        nextBefore:
          direction === 'newer'
            ? (previous?.nextBefore ?? null)
            : (page.next_before ?? null),
        hasNewer:
          direction === 'older'
            ? (previous?.hasNewer ?? false)
            : (page.has_newer ?? false),
        nextAfter:
          direction === 'older'
            ? (previous?.nextAfter ?? null)
            : (page.next_after ?? null),
      },
    };
  }

  @state()
  private loadedActivity: Record<string, RuntimeSessionActivityItem[]> = {};
  /** Latest activity re-read; an older answer that lands late is dropped. */
  private activityReadSeq = 0;
  private loadingTurnId: string | null = null;

  /**
   * Approval rows per session, scoped by `runtime_session_id`.
   *
   * `{}` for a session whose approvals have not been read yet, which the chat
   * view renders as "no approval is blocking" rather than as a claim that
   * none exist. Refreshed on selection and on the `approvals` topic.
   */
  @state()
  private loadedApprovals: Record<
    string,
    Array<{ id: string; status: string; requested_at?: string }>
  > = {};

  /** Index into the active session's browser steps shown full size, or -1. */
  @state()
  private browserStepViewerIndex = -1;
  @state() private loadedMediaSync: Record<string, MediaSyncResponse> = {};
  @state() private selectedRecordingId = '';
  @state() private recordingActivityId: string | null = null;
  private recordingLastUserScroll = -Infinity;

  private get selectedRecording() {
    return (
      this.recordings.find((item) => item.id === this.selectedRecordingId) ??
      this.recordings[0]
    );
  }
  private get recordings() {
    return Object.values(this.activeArtifacts).filter(
      (item) => item.kind === 'recording' || item.kind === 'screencast'
    );
  }
  private get recordingSync(): RecordingSync | undefined {
    return this.loadedMediaSync[this.activeSessionId || '']?.recordings?.find(
      (item) => item.artifact_id === this.selectedRecording?.id
    );
  }
  private get recordingEnabled(): boolean {
    return (
      this.enabledFeatures.syncedRecordingPlayer &&
      !!this.selectedRecording?.media_timing &&
      this.selectedRecording.availability === 'available' &&
      this.selectedRecording.content_type !== 'image/gif'
    );
  }
  private get recordingPlayer(): SessionRecordingPlayer | null {
    return this.renderRoot.querySelector('session-recording-player');
  }
  private seekRecording(activityId: string): void {
    void this.recordingPlayer?.seekActivity(activityId);
  }
  private recordingUnavailable(
    event: CustomEvent<{
      sessionId: string;
      artifactId: string;
      availability: string;
    }>
  ): void {
    const { sessionId, artifactId, availability } = event.detail;
    const cached = this.loadedArtifacts[sessionId];
    const artifact = cached?.byId[artifactId];
    if (!artifact) return;
    if (
      sessionId === this.activeSessionId &&
      artifactId === this.selectedRecording?.id
    )
      this.recordingActivityId = null;
    this.loadedArtifacts = {
      ...this.loadedArtifacts,
      [sessionId]: {
        ...cached,
        byId: { ...cached.byId, [artifactId]: { ...artifact, availability } },
      },
    };
  }
  private recordingPlayhead(
    event: CustomEvent<{ activityId: string | null }>
  ): void {
    this.recordingActivityId = event.detail.activityId;
    if (
      !this.recordingActivityId ||
      Date.now() - this.recordingLastUserScroll < 5000
    )
      return;
    const selector =
      this.replayMode === 'conversation'
        ? 'session-chat-view'
        : 'session-replay-panel';
    const host = this.renderRoot.querySelector(selector) as
      | (Element & { scrollToRecordingActivity?: (id: string) => boolean })
      | null;
    if (host?.scrollToRecordingActivity?.(this.recordingActivityId)) return;
    const row = host?.shadowRoot?.querySelector(
      `[data-recording-activity="${CSS.escape(this.recordingActivityId)}"]`
    );
    row?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  private renderRecordingPlayer() {
    if (!this.enabledFeatures.syncedRecordingPlayer || !this.recordings.length)
      return nothing;
    return html`<session-recording-player
      .sessionId=${this.activeSessionId || ''}
      .recordings=${this.recordings}
      .sync=${this.loadedMediaSync[this.activeSessionId || '']?.recordings ?? []}
      .selectedId=${this.selectedRecording?.id ?? ''}
      @recording-selected=${(event: CustomEvent<{ artifactId: string }>) => {
        this.selectedRecordingId = event.detail.artifactId;
        this.recordingActivityId = null;
      }}
      @recording-playhead=${this.recordingPlayhead}
      @recording-unavailable=${this.recordingUnavailable}
    ></session-recording-player>`;
  }

  /** Artifact descriptors per session, by artifact id. */
  @state()
  private loadedArtifacts: Record<
    string,
    {
      byId: Record<string, RuntimeSessionArtifactDescriptor>;
      truncated: boolean;
    }
  > = {};
  /** Header kind filter applied to the timeline, or null. */
  @state()
  private artifactKindFilter: ArtifactKindGroup | null = null;
  /** Index into the active session's image artifacts shown full size, or -1. */
  @state()
  private artifactViewerIndex = -1;
  /** Artifact row highlighted after a `?artifact=` landing or a lineage jump. */
  @state()
  private highlightedArtifactId: string | null = null;
  /** `focusArtifactId` already scrolled to, so live reloads do not re-jump. */
  private landedArtifactId: string | null = null;

  @state()
  private loadedRequests: Record<string, RuntimeSessionRequestItem[]> = {};

  @state()
  private loadedRequestPages: Record<string, EventPageState> = {};

  @state()
  private requestsFailedOnly = false;

  @state()
  private requestsView = false;

  @state()
  private loadingRequestsForSessionId: string | null = null;

  @state()
  private requestFailedCount: Record<string, number> = {};

  // Whole-session prompt-cache rollup per session id. Sent with every requests
  // page (it covers the session, not the page), so the latest response wins.
  @state()
  private requestCacheSummary: Record<
    string,
    RuntimeSessionCacheSummary | undefined
  > = {};

  // Subscription workload and its API-equivalent estimate per session id,
  // whole-session like the cache rollup (#2592).
  @state()
  private requestSubscriptionUsage: Record<
    string,
    SubscriptionUsageSummary | null
  > = {};

  @state()
  private budgetDialogSession: ObservedSession | null = null;

  @state()
  private budgetDialogLimit = '50';

  @state()
  private budgetDialogPeriod = 'daily';

  @state()
  private budgetDialogBusy = false;

  @state()
  private budgetDialogResult: string | null = null;

  @state()
  private loadedEventDetails: Record<string, FlowGatewayEvent> = {};

  @state()
  private loadedInteractionSummaries: Record<
    string,
    RuntimeSessionInteractionSummary
  > = {};

  @state()
  private loadedOptimizations: Record<
    string,
    RuntimeSessionOptimizationResponse
  > = {};

  @state()
  private loadedOptimizationActions: Record<
    string,
    RuntimeSessionOptimizationAppliedAction[]
  > = {};

  @state()
  private applyingOptimizationSuggestionId: string | null = null;

  // Async analysis job state per session id: 'analyzing' while a job is
  // pending/running (submit + poll), 'failed' after a failed job until retry.
  @state()
  private optimizationJobStates: Record<string, 'analyzing' | 'failed'> = {};

  // Live poll timers per session id, cleared on completion/disconnect.
  private optimizationJobPollTimers: Record<string, number> = {};

  // Last submitted analysis options per session id so Retry re-runs the same
  // scope/model selection.
  private optimizationJobOptions: Record<
    string,
    OptimizationJobRequestOptions
  > = {};

  // Similar sessions, per session id, kept once loaded: the answer depends on
  // a corpus that changes slowly, and an operator flipping between two
  // sessions should not pay for a vector query each time.
  @state()
  private loadedSimilarSessions: Record<string, SimilarSessionsResponse> = {};

  @state()
  private loadingSimilarForSessionId: string | null = null;

  @state()
  private similarSessionsError = '';

  @state()
  private aiModels: AIModel[] = [];

  @state()
  private loading = false;

  @state()
  private loadingSessionId: string | null = null;

  @state()
  private loadingMoreEventsForSessionId: string | null = null;

  @state()
  private loadingReplayMetadataForSessionId: string | null = null;

  @state()
  private loadingOptimizationForSessionId: string | null = null;

  @state()
  private loadingEventDetails = new Set<string>();

  @state()
  private loadingInteractionSummaries = new Set<string>();

  @state()
  private error: string | null = null;

  @state()
  private replayMode: SessionReplayMode = 'timeline';

  /**
   * Newest-first views stay at their start; scrolling down to read pauses
   * them. The conversation view reads the same state and pins its own end.
   */
  private readonly follow = new FollowLatest(this, {
    edge: 'start',
    container: () =>
      this.replayMode === 'conversation'
        ? null
        : this.renderRoot?.querySelector<HTMLElement>('.content'),
  });

  /** The part that takes `--session-room`, for the page that measures it. */
  get box(): HTMLElement | null {
    return this.renderRoot?.querySelector<HTMLElement>('.full-layout') ?? null;
  }

  @state()
  private summarizeVisibleContent = false;

  @state()
  private searchQuery = '';
  @state() private foundSessions: ObservedSession[] | null = null;
  @state() private foundSnippets: Record<string, string> = {};
  @state() private foundTurns: Record<string, string> = {};
  @state() private searchNotice = '';
  @state() private finderFailed = false;
  private finderController?: AbortController;
  private finderSequence = 0;
  private finderDebounce?: ReturnType<typeof setTimeout>;

  private async findSessions(): Promise<void> {
    const sequence = ++this.finderSequence;
    const query = this.searchQuery.trim();
    if (!query) {
      this.foundSessions = null;
      this.foundSnippets = {};
      this.foundTurns = {};
      this.searchNotice = '';
      return;
    }
    this.finderFailed = false;
    this.searchNotice = 'Searching...';
    this.finderController?.abort();
    const controller = new AbortController();
    this.finderController = controller;
    try {
      const page = await findRuntimeSessions(
        {
          query,
          limit: 100,
          ...(this.scope === 'managed_agent'
            ? { agent: this.scopeId }
            : this.scope === 'account'
              ? {}
              : {
                  sessionIds: this.observedSessions
                    .map((row) => row.id)
                    .filter((id) => /^[0-9a-f-]{36}$/i.test(id))
                    .slice(0, 500),
                }),
        },
        controller.signal
      );
      if (sequence !== this.finderSequence) return;
      this.foundSessions = normalizeObservedSessions(
        [...page.items, ...(page.related_sessions ?? [])],
        { preserveOrder: true }
      );
      this.foundSnippets = page.matching_snippets ?? {};
      this.foundTurns = page.matching_turns ?? {};
      const known = new Map(this.observedSessions.map((row) => [row.id, row]));
      this.foundSessions = this.foundSessions.map((row) =>
        sessionCostWithheld(known.get(row.id)?.raw)
          ? withoutSessionCost(row)
          : row
      );
      const matches = new Map(this.foundSessions.map((row) => [row.id, row]));
      this.observedSessions = [
        ...this.observedSessions.map((row) => matches.get(row.id) ?? row),
        ...this.foundSessions.filter((row) => !known.has(row.id)),
      ];
      this.searchNotice =
        page.search_warning ||
        (page.has_more ? 'More matches are available in Sessions.' : '');
    } catch {
      if (sequence !== this.finderSequence) return;
      this.finderFailed = true;
      this.searchNotice = 'Search is unavailable.';
    }
  }

  @state()
  private optimizeHintDismissed = readOptimizeHintDismissed();

  private unsubscribeRealtime?: () => void;
  private unsubscribeRealtimeState: (() => void) | null = null;
  /** Last socket state the manager reported, or null before it reports one. */
  @state()
  private realtimeState: ConnectionState | null = null;
  private readonly activity = new ActivityRefresh(
    () => void this.loadSessions({ preserveSelection: true, soft: true })
  );

  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }

      .observer {
        display: grid;
        gap: var(--sl-spacing-large);
        min-height: 0;
      }

      .observer.with-sidebar {
        position: relative;
        grid-template-columns: minmax(280px, var(--list-width, 360px)) minmax(
            0,
            1fr
          );
      }
      .list-divider {
        position: absolute;
        inset-block: 0;
        left: var(--list-width, 360px);
        width: var(--sl-spacing-large, 24px);
        touch-action: none;
        cursor: col-resize;
        display: grid;
        place-items: center;
        z-index: 1;
      }
      .list-divider::before {
        content: '';
        height: 48px;
        width: 4px;
        border-radius: 2px;
        background: var(--sl-color-neutral-400);
      }
      .list-divider:is(:hover, :focus-visible)::before {
        background: var(--console-link-color);
      }
      .observer.with-sidebar:has(.list-divider:active) {
        transition: none;
      }
      [data-session-family] {
        margin-top: var(--sl-spacing-small);
        font-size: var(--console-text-body, 14px);
        line-height: 1.5;
        overflow-wrap: anywhere;
      }
      .summaries-off {
        margin: 0;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      .summaries-off a {
        color: var(--console-link-color);
      }
      [data-session-family] summary,
      .analysis-tools summary {
        color: var(--console-link-color);
        cursor: pointer;
      }
      [data-session-family] a {
        color: var(--console-link-color);
      }
      .analysis-tools {
        font-size: var(--console-text-body, 14px);
      }
      .analysis-tools[open] summary {
        margin-bottom: var(--sl-spacing-x-small);
      }
      /* Live desktop (#870): the viewer sits beside the timeline so model
         turns, tool calls and the screen can be read together. */
      .desktop-split {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(320px, 45%);
        gap: var(--sl-spacing-large);
        min-width: 0;
        align-items: start;
      }

      .desktop-panel {
        position: sticky;
        top: var(--sl-spacing-medium);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        min-width: 0;
      }

      .desktop-panel-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        font-weight: var(--sl-font-weight-semibold);
      }

      @media (max-width: 1100px) {
        .desktop-split {
          grid-template-columns: minmax(0, 1fr);
        }
      }

      /* Collapsed list: single column, transcript takes the full width and a
         compact picker bar replaces the sidebar. */
      .observer.sidebar-collapsed {
        grid-template-columns: minmax(0, 1fr);
      }

      /* Animated hand-off between list and picker bar: the sidebar column
         visibly shrinks shut (or grows open) before the DOM swap, so the
         list's disappearance reads as "it slid away" rather than a sudden
         vanish new users cannot place. Both endpoints are minmax() tracks
         because grid-track interpolation requires matching functions. */
      .observer.with-sidebar.sidebar-anim-closed {
        grid-template-columns: minmax(0px, 0px) minmax(0, 1fr);
      }

      /* The collapse animation only needs the column clipped sideways. The
         full layout gives the panel a fixed height, so the list must keep
         scrolling vertically: a plain overflow: hidden here outranked the
         .sidebar rule below and cut the list off past the first screen. */
      .observer.with-sidebar .sidebar {
        min-width: 0;
        overflow-x: hidden;
        overflow-y: auto;
      }

      .observer.with-sidebar.sidebar-anim-closed .sidebar {
        opacity: 0;
      }

      @media (prefers-reduced-motion: no-preference) {
        .observer.with-sidebar {
          transition: grid-template-columns 250ms ease;
        }

        .observer.with-sidebar .sidebar {
          transition: opacity 200ms ease;
        }

        /* The picker bar takes the stage right after the column closes; a
           short fade-in ties it to the just-departed list. */
        .session-picker-bar {
          animation: picker-bar-enter 200ms ease;
        }

        @keyframes picker-bar-enter {
          from {
            opacity: 0;
            transform: translateY(-4px);
          }
          to {
            opacity: 1;
            transform: translateY(0);
          }
        }
      }

      .session-picker-bar {
        align-items: center;
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-0);
        display: flex;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .session-picker-bar .picker-select {
        flex: 1;
        font: inherit;
        max-width: 480px;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
      }

      .session-heading h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
        overflow-wrap: anywhere;
      }
      .session-identity,
      .session-facts {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .session-identity {
        margin-top: var(--sl-spacing-x-small);
      }
      .session-facts {
        border-block: 1px solid var(--console-hairline);
        margin: var(--sl-spacing-small) 0 0;
        padding-block: var(--sl-spacing-small);
        justify-content: flex-start;
      }
      .session-facts div {
        display: flex;
        gap: var(--sl-spacing-x-small);
      }
      .session-facts dd {
        margin: 0;
        color: var(--sl-color-neutral-900);
        font-variant-numeric: tabular-nums;
      }
      .session-id {
        display: inline-flex;
        align-items: center;
      }
      .skip-detail {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
      }
      .skip-detail:focus {
        position: relative;
        width: auto;
        height: auto;
        clip-path: none;
        padding: var(--sl-spacing-small);
        display: block;
      }
      .back-to-list {
        display: none;
      }

      .sidebar,
      .content {
        min-height: 0;
        overflow: auto;
      }

      .toolbar,
      .mode-row,
      .summary-row {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }

      /*
       * The control row is a group, not a spread: with Talk added it wraps at
       * 1440, and space-between would strand the leftover buttons at opposite
       * ends of the second line.
       */
      .session-modes {
        display: inline-flex;
        flex-wrap: wrap;
        gap: 2px;
      }
      .session-modes button {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 32px;
        padding: 4px 10px;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-neutral-800);
        background: var(--sl-color-neutral-0);
        font: inherit;
        font-size: var(--console-text-meta, 13px);
        cursor: pointer;
      }
      .session-modes button:hover {
        border-color: var(--console-link-color);
      }
      .session-modes button:focus-visible {
        outline: 2px solid var(--console-link-color);
        outline-offset: 2px;
      }
      .session-modes button[aria-pressed='true'] {
        color: var(--console-link-color);
        background: var(--console-selected-tint);
        border-color: currentColor;
        font-weight: 600;
      }
      @media (max-width: 720px) {
        .session-modes button,
        .analysis-tools summary {
          min-height: 44px;
        }
      }
      .mode-row {
        justify-content: flex-end;
      }

      /* DESIGN "Destructive actions": a large gap before the destructive
         button so it is not next to the button beside it. */
      .mode-row .destructive {
        margin-left: var(--sl-spacing-large);
      }

      /* Stop and End session are one destructive group (#1483). */
      .mode-row .destructive + .destructive {
        margin-left: 0;
      }

      /* Phone: 44px tap targets for Stop and End session (DESIGN.md D24). */
      @media (max-width: 720px) {
        .mode-row sl-button {
          --sl-input-height-small: 44px;
        }
        .session-id sl-copy-button::part(button) {
          min-height: 44px;
          min-width: 44px;
        }
      }

      .content {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      /* The content panel owns scrolling. Its children must retain their
         natural height, including errors and toolbars above long transcripts. */
      .content > * {
        flex-shrink: 0;
      }

      /* Shoelace's display: contents host otherwise exposes its shrinking
         internal base as the flex item. Give the alert its own layout box. */
      .content > sl-alert {
        display: block;
      }

      /* A row in the card, not a box inside it (depth limit two): a
         hairline under the controls separates them from the transcript. */
      .toolbar {
        border-bottom: 1px solid var(--console-hairline);
        padding: 0 0 var(--sl-spacing-small);
      }
      /* In a case the id and the menu share one line, not two bands. */
      .case-row {
        align-items: flex-start;
        border-bottom: 1px solid var(--console-hairline);
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-medium);
        padding-bottom: var(--sl-spacing-small);
      }
      .case-row .session-heading {
        flex: 1 1 12rem;
        min-width: 0;
      }
      .case-row .toolbar {
        border: 0;
        margin-inline-start: auto;
        padding: 0;
      }
      .toolbar sl-button[hidden] {
        display: none;
      }

      .meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .live-indicator {
        align-items: center;
        background: var(--sl-color-neutral-100);
        border-radius: 999px;
        color: var(--sl-color-neutral-600);
        display: inline-flex;
        font-size: 0.72rem;
        font-weight: 700;
        gap: 5px;
        letter-spacing: 0.04em;
        padding: 3px 8px;
        text-transform: uppercase;
      }

      .live-dot {
        background: var(--sl-color-success-500);
        border-radius: 999px;
        height: 7px;
        width: 7px;
      }

      /* Zero sessions: a slim pill instead of a toolbar of dead controls. */
      .toolbar-waiting {
        background: transparent;
        border: none;
        justify-content: flex-start;
        padding: 0;
      }

      .live-indicator.pulsing {
        background: var(--sl-color-success-100);
        color: var(--sl-color-success-700);
      }

      .empty,
      .loading {
        color: var(--sl-color-neutral-600);
        padding: var(--sl-spacing-x-large);
        text-align: center;
      }

      /* Optimize first-use hint: the last line of the session toolbar, in
       meta text. It used to be a boxed, cyan-ruled bar of its own, a third
       surface inside the card. */
      .optimize-hint {
        align-items: baseline;
        color: var(--console-meta-color);
        display: flex;
        flex-basis: 100%;
        font-size: var(--console-text-meta);
        gap: var(--sl-spacing-x-small);
        line-height: 1.5;
      }

      .optimize-hint-body {
        flex: 1;
        min-width: 0;
      }

      .optimize-hint-link {
        color: var(--sl-color-primary-600);
        cursor: pointer;
        font-weight: var(--sl-font-weight-semibold);
        text-decoration: underline;
        white-space: nowrap;
      }

      .optimize-hint-dismiss {
        background: none;
        border: none;
        color: var(--console-meta-color);
        cursor: pointer;
        font-size: var(--sl-font-size-medium);
        line-height: 1;
        padding: 0 2px;
      }

      /* Entry motion: one 250ms ease-out fade + 2px rise on first render,
       inside the DESIGN.md budget and behind the reduced-motion guard. */
      @media (prefers-reduced-motion: no-preference) {
        .optimize-hint {
          animation: optimize-hint-enter 250ms ease-out;
        }

        @keyframes optimize-hint-enter {
          from {
            opacity: 0;
            transform: translateY(2px);
          }
          to {
            opacity: 1;
            transform: translateY(0);
          }
        }
      }

      .observer.list-detail {
        grid-template-columns: minmax(0, 1fr);
        transition: none;
      }

      .observer.list-detail:not(.show-detail) > .content,
      .observer.list-detail:not(.show-detail) > .desktop-split,
      .observer.list-detail.show-detail > .sidebar {
        display: none;
      }
      .list-detail .back-to-list {
        display: inline-flex;
        align-self: flex-start;
        min-height: 44px;
        align-items: center;
      }

      @media (max-width: 950px) {
        .list-divider {
          display: none;
        }
        .observer.with-sidebar {
          grid-template-columns: minmax(0, 1fr);
        }
        .observer.full-layout {
          height: auto !important;
          min-height: 0;
        }
        .full-layout .sidebar,
        .full-layout .content {
          overflow: visible;
        }
      }
    `,
  ];

  private readonly handleInspectRequests = (event: Event): void => {
    const detail = (event as CustomEvent).detail || {};
    void this.openRequestsView({
      failedOnly: Boolean(detail.failedOnly),
      eventIds: detail.eventIds || [],
    });
  };

  private readonly handleCreateBudget = (): void => {
    this.budgetDialogResult = null;
    this.budgetDialogSession = this.activeSession;
  };

  @state() private summarySetting: SessionSummarySetting | null = null;
  private summarySettingRead = false;

  connectedCallback(): void {
    super.connectedCallback();
    this.replayMode = this.caseMode
      ? this.caseMode === 'live'
        ? 'conversation'
        : this.caseMode
      : (this.replayModeFromUrl() ?? this.defaultReplayMode);
    // An invalid/unavailable ?replay= value (e.g. a stale optimize link with
    // the feature off) falls back to the default mode above. Clean the
    // param up front so the URL never advertises a mode that is not active.
    this.syncReplayModeToUrl();
    this.connectRealtime();
    // These typed optimization actions bubble up from the replay panel (and its
    // dialogs). Listen on the host so the buttons actually do something.
    this.addEventListener(
      'session-inspect-requests',
      this.handleInspectRequests
    );
    this.addEventListener('session-create-budget', this.handleCreateBudget);
    if (this.replayMode === 'optimize') void this.loadAIModels();
    void this.loadSessions();
  }

  /**
   * Read once, when the open session has no summary. It only explains that,
   * so it fails silently.
   */
  private async loadSummarySetting(): Promise<void> {
    if (this.summarySettingRead || this.caseMode) return;
    const raw = this.activeSession?.raw as { summary?: string } | undefined;
    if (!raw || raw.summary) return;
    this.summarySettingRead = true;
    this.summarySetting = await getSessionSummarySetting().catch(() => null);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    ++this.listRequest;
    clearTimeout(this.finderDebounce);
    this.finderSequence++;
    this.finderController?.abort();
    this.finderFailed = false;
    ++this.pinnedSessionRequest;
    this.pinnedSessionPending = null;
    this.clearSessionControl();
    this.clearDesktopRecheck();
    // Reconnecting looks the endpoint up afresh.
    this.desktopLookupKey = null;
    this.unsubscribeRealtime?.();
    this.removeEventListener(
      'session-inspect-requests',
      this.handleInspectRequests
    );
    this.removeEventListener('session-create-budget', this.handleCreateBudget);
    this.activity.reset();
    this.clearSidebarAnimationTimer();
    for (const sessionId of Object.keys(this.optimizationJobPollTimers)) {
      this.clearOptimizationJobPollTimer(sessionId);
    }
  }

  willUpdate(changed: Map<string | number | symbol, unknown>): void {
    // When the authorized detail replaces its loading region, transfer
    // focus only if the reader still owns it and the same session won.
    if (
      (changed.has('activeSessionId') || changed.has('pinnedSessionPending')) &&
      this.selectedSessionId &&
      this.activeSessionId === this.selectedSessionId &&
      !this.pinnedSessionPending &&
      this.shadowRoot?.activeElement?.id === 'session-detail'
    ) {
      void this.focusDetail();
    }
    if (
      this.caseMode &&
      changed.has('hideCost') &&
      this.selectedSessionId &&
      !this.sessions?.length
    ) {
      // A pinned case can resolve before its cost check. Only a fresh detail
      // may replace the withheld pin when that decision changes.
      if (this.hideCost) {
        this.observedSessions = this.observedSessions.map(withoutSessionCost);
      } else if (
        changed.get('hideCost') === true &&
        this.observedSessions.some(
          (row) =>
            row.id === this.selectedSessionId && sessionCostWithheld(row.raw)
        )
      ) {
        this.failedPinnedSessionId = null;
        // The read that produced the withheld pin may still be settling.
        // Replace it: treating it as this recheck would keep the cost hidden.
        this.pinnedSessionPending = null;
        void this.loadPinnedSession(this.selectedSessionId);
      }
    }
    if (changed.has('caseMode') && this.caseMode) {
      const mode: SessionReplayMode =
        this.caseMode === 'live' ? 'conversation' : this.caseMode;
      if (this.caseMode !== 'live') this.requestsView = false;
      this.setReplayMode(mode);
    }
    if (
      changed.has('selectedSessionId') &&
      changed.get('selectedSessionId') !== undefined
    ) {
      ++this.pinnedSessionRequest;
      this.pinnedSessionPending = null;
      this.pinnedSessionError = null;
      this.failedPinnedSessionId = null;
      if (this.selectedSessionId === null) this.activeSessionId = null;
      if (this.listDetail && !this.caseMode) {
        this.requestsView = false;
        this.replayMode = this.replayModeFromUrl() ?? this.defaultReplayMode;
      }
    }
    if (changed.has('scopeId') && changed.get('scopeId') !== undefined) {
      this.finderSequence++;
      this.finderController?.abort();
      this.finderFailed = false;
      this.foundSessions = null;
      this.foundSnippets = {};
      this.foundTurns = {};
      this.searchNotice = '';
      this.searchQuery = '';
      ++this.pinnedSessionRequest;
      this.pinnedSessionPending = null;
      this.pinnedSessionError = null;
      this.failedPinnedSessionId = null;
      this.observedSessions = [];
      this.costRefused = false;
      ++this.listRequest;
      this.activeSessionId = null;
    }
    if (changed.has('sessions') && this.sessions) {
      ++this.listRequest;
      this.loading = false;
    }
    if (
      changed.has('sessions') ||
      changed.has('scopeId') ||
      changed.has('serverOrdered')
    ) {
      this.applySessions(this.sessions || []);
    } else if (
      changed.has('selectedSessionId') &&
      this.selectedSessionId === null
    ) {
      this.applySessions(null);
    }
    if (
      changed.has('selectedSessionId') &&
      !changed.has('sessions') &&
      !changed.has('scopeId') &&
      this.selectedSessionId !== null
    ) {
      if (
        this.observedSessions.some(
          (session) => session.id === this.selectedSessionId
        )
      )
        void this.selectSession(this.selectedSessionId);
      else {
        this.activeSessionId = null;
        void this.loadPinnedSession(this.selectedSessionId);
      }
    }
  }

  public async reload(): Promise<void> {
    await this.loadSessions({ preserveSelection: true });
  }

  public async reloadActiveSession(): Promise<void> {
    if (!this.activeSessionId) return;
    delete this.loadedEvents[this.activeSessionId];
    delete this.loadedReplayMetadata[this.activeSessionId];
    delete this.loadedEventPages[this.activeSessionId];
    delete this.loadedActivity[this.activeSessionId];
    await this.selectSession(this.activeSessionId, { force: true });
  }

  private get enabledFeatures(): Required<SessionObserverFeatures> {
    return { ...DEFAULT_FEATURES, ...this.features };
  }

  private connectRealtime(): void {
    const unsubscribers = [
      unifiedWebSocketManager.subscribe('gateway_activity', (message) =>
        this.handleGatewayActivity(message)
      ),
      unifiedWebSocketManager.subscribe('runtime_sessions', (message) =>
        this.handleRuntimeSessionActivity(message)
      ),
      // Approvals never arrive on `gateway_activity` or `runtime_sessions`,
      // so a session waiting on a decision used to sit silent until the next
      // model request woke something else. This is the only topic that says
      // "somebody is waiting for you".
      unifiedWebSocketManager.subscribe('approvals', (message) =>
        this.handleApprovalActivity(message)
      ),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) unsubscribe();
      this.unsubscribeRealtimeState?.();
      this.unsubscribeRealtimeState = null;
    };
    this.unsubscribeRealtimeState = unifiedWebSocketManager.onStateChange(
      (state) => {
        this.realtimeState = state;
        if (this.listDetail) {
          this.clearSessionControl();
          if (state === ConnectionState.CONNECTED)
            void this.checkSessionControl();
        }
      }
    );
    // Read the state that is already true, not just the transitions after
    // subscribing: a socket that connected before this view mounted would
    // otherwise read as `unknown` until its next reconnect.
    this.realtimeState = unifiedWebSocketManager.getState();
    if (this.listDetail && this.hasUpdated) void this.checkSessionControl();
    void unifiedWebSocketManager.connect();
  }

  /**
   * An approval was created, decided, expired or cancelled.
   *
   * Only the active session is re-read, and only for the pending set: the
   * conversation needs "is somebody waiting on me?", not a decision log. A
   * payload naming another session is ignored outright rather than filtered,
   * so an approval raised by a session nobody is watching cannot refetch
   * rows under the one that is.
   */
  private handleApprovalActivity(message: any): void {
    const payload = message?.payload ?? {};
    const sessionId = payload.runtime_session_id ?? message?.runtime_session_id;
    if (!sessionId || sessionId !== this.activeSessionId) return;
    void this.loadApprovalsForSession(sessionId);
  }

  /**
   * Read the active session's pending approvals.
   *
   * Failures are swallowed on purpose: an approval read that 403s must not
   * blank a replay the operator is already reading. The line then falls back
   * to whatever the gateway observed, which is a weaker but true answer.
   */
  private async loadApprovalsForSession(sessionId: string): Promise<void> {
    try {
      const rows = await listApprovalRequests({
        runtime_session_id: sessionId,
        status: 'pending',
        limit: 100,
      });
      this.loadedApprovals = {
        ...this.loadedApprovals,
        [sessionId]: requestsHoldingAgentUp(rows),
      };
    } catch (error) {
      // Deliberately not surfaced: an approvals read that fails must not
      // blank a replay the operator is already reading. The previously known
      // set is kept, so the line can be briefly stale rather than wrongly
      // claiming nothing is waiting.
      console.error('Failed to refresh session approvals:', error);
    }
  }

  /**
   * Socket health, reported next to the activity line rather than merged into
   * it.
   *
   * `null` before the first state notification, so the line says "reconnecting"
   * only once the manager has actually told us something. Until then the
   * activity line falls back to the last observed event, which is the truth we
   * can still defend.
   */
  private get realtimeConnected(): boolean | null {
    if (this.realtimeState === null) return null;
    return this.realtimeState === ConnectionState.CONNECTED;
  }

  private handleRuntimeSessionActivity(message: any): void {
    const payload = message?.payload ?? {};
    if (!this.matchesScope(payload)) return;
    // The runner may have gone offline or come back: re-read the control
    // mode of the open runner session (debounced in the element).
    if (
      payload.runtime_session_id &&
      payload.runtime_session_id === this.activeSessionId
    ) {
      this.renderRoot
        .querySelector<RunnerSessionControls>('runner-session-controls')
        ?.refreshControl();
    }
    // An operator message (a note, or a command that starts a new turn) is a
    // timeline row with no gateway twin, so nothing else would put it on the
    // open session until the agent's next call. Re-read that session's
    // timeline now: the person who typed it is usually watching.
    if (
      payload.activity_type === 'agent_control_message' &&
      payload.runtime_session_id &&
      payload.runtime_session_id === this.activeSessionId
    ) {
      void this.refreshActivity(payload.runtime_session_id);
    }
    this.scheduleScopeRefresh();
  }

  /** Re-read one loaded session's activity timeline in place. */
  private async refreshActivity(sessionId: string): Promise<void> {
    if (!this.loadedActivity[sessionId] || this.loadingSessionId === sessionId)
      return;
    const seq = ++this.activityReadSeq;
    try {
      const activity = await getAccountRuntimeSessionActivityTimeline(
        sessionId,
        {
          around: this.focusTurnId,
        }
      );
      // The selection may have moved while the read was in flight, or a
      // newer read (another linked note) may have started after this one.
      if (!this.loadedActivity[sessionId] || seq !== this.activityReadSeq) {
        return;
      }
      this.loadedActivity = {
        ...this.loadedActivity,
        [sessionId]: activity.items || [],
      };
      this.rememberActivityPage(sessionId, activity);
    } catch (error) {
      // The scheduled scope refresh still runs; a failed read here only
      // means the row shows up a little later.
      console.error('Failed to refresh session activity:', error);
    }
  }

  private handleGatewayActivity(message: any): void {
    const payload = message?.payload ?? {};
    if (!this.matchesScope(payload)) return;

    const sessionId = payload.runtime_session_id;
    if (!sessionId) {
      this.scheduleScopeRefresh();
      return;
    }

    if (this.activeSessionId === sessionId && this.loadedEvents[sessionId]) {
      const event: FlowGatewayEvent = {
        id: message.id || randomUuid(),
        execution_id: message.execution_id || '',
        timestamp: payload.timestamp || new Date().toISOString(),
        type: message.type,
        payload: {
          ...payload,
          outcome:
            message.type === 'model_gateway_request_started'
              ? 'pending'
              : payload.status_code >= 400
                ? 'error'
                : 'success',
        },
      };
      const currentEvents = this.loadedEvents[sessionId] || [];
      this.loadedEvents = {
        ...this.loadedEvents,
        [sessionId]: this.mergeEvents(
          [
            this.hideActiveCost || sessionCostWithheld(payload)
              ? withoutEventCost(event)
              : event,
          ],
          currentEvents
        ),
      };
      const currentPage = this.loadedEventPages[sessionId];
      if (currentPage) {
        this.loadedEventPages = {
          ...this.loadedEventPages,
          [sessionId]: {
            ...currentPage,
            total: currentPage.total === null ? null : currentPage.total + 1,
          },
        };
      }
    }
    this.scheduleScopeRefresh();
  }

  private matchesScope(payload: Record<string, any>): boolean {
    if (!this.scopeId) return true;
    if (this.scope === 'runtime_session') {
      return payload.runtime_session_id === this.scopeId;
    }
    if (this.scope === 'managed_agent') {
      return payload.managed_agent_id === this.scopeId;
    }
    if (this.scope === 'api_key') {
      return payload.api_key_id === this.scopeId;
    }
    if (this.scope === 'ai_model') {
      return payload.ai_model_id === this.scopeId;
    }
    return true;
  }

  private scheduleScopeRefresh(): void {
    this.activity.prompt();
  }

  private loadSessions(
    options: { preserveSelection?: boolean; soft?: boolean } = {}
  ): Promise<void> {
    return this.activity.run(() => this.readSessions(options));
  }

  private async readSessions(options: {
    preserveSelection?: boolean;
    soft?: boolean;
  }): Promise<void> {
    const request = ++this.listRequest;
    // Parent views often pass `.sessions`: reuse them and skip a second list
    // fetch (events still load on selection).
    if (this.sessions) {
      // Replaying the parent's old page on a socket tick can undo a newer
      // search refusal. Parent-owned lists refresh through their own reads.
      if (options.soft) return;
      this.applySessions(this.sessions, options.preserveSelection ?? true);
      return;
    }
    if (!options.soft) this.loading = true;
    this.error = null;
    try {
      let rows: SessionInput[] = [];
      let refused = false;
      if (this.scope === 'runtime_session' && this.scopeId) {
        const detail = await getAccountRuntimeSessionDetail(this.scopeId);
        rows = [detail.session, ...(detail.related_sessions ?? [])];
      } else if (this.scope === 'managed_agent' && this.scopeId) {
        const detail = await getAccountAgent(this.scopeId);
        rows = detail.sessions ?? [];
        refused = sessionCostWithheld(detail.agent);
      } else if (this.scope === 'api_key' && this.scopeId) {
        const summary = await getApiKeyGatewayUsageSummary(this.scopeId);
        rows = summary.usage_by_session as unknown as SessionInput[];
      } else if (this.scope === 'ai_model' && this.scopeId) {
        const sessions = await getAIModelRuntimeSessions(this.scopeId, {
          limit: 50,
          status: 'all',
        });
        refused = sessionCostWithheld(sessions);
        rows = sessions.items;
      } else {
        const sessions = await getAccountRuntimeSessions({
          limit: 50,
          status: 'all',
        });
        refused = sessionCostWithheld(sessions);
        rows = sessions.items;
      }
      if (request !== this.listRequest) return;
      this.costRefused = refused;
      this.applySessions(rows, options.preserveSelection);
    } catch (error) {
      if (request !== this.listRequest) return;
      this.costRefused = true;
      console.error('Failed to load session observer data:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to load sessions';
    } finally {
      if (request === this.listRequest) this.loading = false;
    }
  }

  /** The page's own read of the pinned session. Used once, for that one. */
  @property({ attribute: false }) earlyDetail?: EarlyDetail;
  private usedDetail?: EarlyDetail;

  private readDetail(id: string): Promise<AccountRuntimeSessionDetailResponse> {
    const early = this.earlyDetail;
    if (!early || early === this.usedDetail || early.id !== id)
      return getAccountRuntimeSessionDetail(id);
    this.usedDetail = early;
    return early.read.catch(() => getAccountRuntimeSessionDetail(id));
  }

  private pinnedSessionRequest = 0;
  private failedPinnedSessionId: string | null = null;
  @state() private pinnedSessionPending: string | null = null;
  @state() private pinnedSessionError: string | null = null;

  private applySessions(
    rows: SessionInput[] | null,
    preserveSelection = true
  ): void {
    let pinned = this.observedSessions.find(
      (session) => session.id === this.selectedSessionId
    );
    if (rows !== null) {
      this.observedSessions = normalizeObservedSessions(rows, {
        preserveOrder: this.serverOrdered,
      });
      // A pinned row or search hit can outlive the page it came from.
      const refused = rows.some(sessionCostWithheld);
      if (refused && pinned) pinned = withoutSessionCost(pinned);
      if (this.foundSessions) {
        const fresh = new Map(
          this.observedSessions.map((row) => [row.id, row])
        );
        this.foundSessions = this.foundSessions.map(
          (row) =>
            fresh.get(row.id) ?? (refused ? withoutSessionCost(row) : row)
        );
      }
      if (
        this.pinnedSessionPending &&
        this.observedSessions.some(
          (row) => row.id === this.pinnedSessionPending
        )
      ) {
        ++this.pinnedSessionRequest;
        this.pinnedSessionPending = null;
      }
    }
    if (
      pinned &&
      !this.observedSessions.some((session) => session.id === pinned.id)
    ) {
      this.observedSessions = [pinned, ...this.observedSessions];
    }
    const requested = this.selectedSessionId ?? this.activeSessionId;
    if (
      this.selectedSessionId !== null &&
      !this.observedSessions.some(
        (session) => session.id === this.selectedSessionId
      )
    ) {
      this.activeSessionId = null;
      void this.loadPinnedSession(this.selectedSessionId);
      return;
    }
    const nextActive =
      preserveSelection &&
      requested &&
      this.observedSessions.some((session) => session.id === requested)
        ? requested
        : this.autoSelect
          ? this.observedSessions[0]?.id || null
          : null;
    if (nextActive && nextActive !== this.activeSessionId) {
      requestAnimationFrame(() => {
        if (
          !this.isConnected ||
          (this.listDetail && !this.selectedSessionId) ||
          (this.selectedSessionId !== null &&
            this.selectedSessionId !== nextActive)
        )
          return;
        void this.selectSession(nextActive);
      });
    } else if (!nextActive) this.activeSessionId = null;
  }

  /** Resolve a pinned session outside the list page through the authorized API. */
  private async loadPinnedSession(sessionId: string): Promise<void> {
    if (
      this.pinnedSessionPending === sessionId ||
      this.failedPinnedSessionId === sessionId
    )
      return;
    const request = ++this.pinnedSessionRequest;
    const scopeId = this.scopeId;
    this.pinnedSessionPending = sessionId;
    this.pinnedSessionError = null;
    try {
      // IDs are a path segment, never an arbitrary API path.
      if (!/^[a-zA-Z0-9_-]+$/.test(sessionId))
        throw new Error('Invalid session');
      const { session, related_sessions = [] } =
        await this.readDetail(sessionId);
      if (
        request !== this.pinnedSessionRequest ||
        scopeId !== this.scopeId ||
        this.selectedSessionId !== sessionId ||
        !this.isConnected
      )
        return;
      if (
        session.id !== sessionId ||
        (this.scope === 'managed_agent' && session.agent_id !== scopeId)
      )
        throw new Error('Session belongs to another agent');
      const refused =
        this.hideCost ||
        (this.scope === 'managed_agent' && this.talkAgent?.cost_withheld) ||
        this.sessions?.some(sessionCostWithheld) ||
        session.cost_withheld;
      if (this.caseMode && session.cost_withheld)
        this.dispatchEvent(new CustomEvent('session-cost-withheld'));
      const pin = refused ? { ...session, ...WITHHELD_SESSION_COST } : session;
      const known = new Set(this.observedSessions.map((row) => row.id));
      const related = related_sessions.filter((row) => !known.has(row.id));
      this.observedSessions = [
        ...normalizeObservedSessions([pin, ...related]),
        ...this.observedSessions.filter((row) => row.id !== sessionId),
      ].map((row) => (refused ? withoutSessionCost(row) : row));
      // Share the authorized pinned row with the account page without a
      // second detail read when the linked session is outside its list.
      if (this.scope === 'account') {
        this.dispatchEvent(
          new CustomEvent('pinned-session-loaded', { detail: pin })
        );
      }
      await this.selectSession(sessionId);
    } catch {
      if (
        request === this.pinnedSessionRequest &&
        scopeId === this.scopeId &&
        this.selectedSessionId === sessionId &&
        this.isConnected
      ) {
        this.failedPinnedSessionId = sessionId;
        this.pinnedSessionError = this.caseMode
          ? 'Updates stopped. Showing the last received turn.'
          : this.listDetail
            ? 'This session is unavailable. Use Back to sessions to choose another one.'
            : this.scope === 'managed_agent'
              ? 'This session is unavailable or does not belong to this agent. Select another session from the list.'
              : 'This session is unavailable. Select another session from the list.';
        this.activeSessionId = null;
      }
    } finally {
      if (request === this.pinnedSessionRequest)
        this.pinnedSessionPending = null;
    }
  }

  private sidebarAnimationTimer: number | null = null;

  private clearSidebarAnimationTimer(): void {
    if (this.sidebarAnimationTimer !== null) {
      window.clearTimeout(this.sidebarAnimationTimer);
      this.sidebarAnimationTimer = null;
    }
  }

  private prefersReducedMotion(): boolean {
    try {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch {
      return false;
    }
  }

  // Animated collapse: shrink the sidebar column shut first, THEN swap in the
  // compact picker bar. The staging teaches new users where the list went,
  // because an instant swap read as the list simply vanishing. Reduced-motion
  // users get the immediate swap they asked for.
  private collapseSidebar(): void {
    if (this.layout === 'full' || this.sidebarCollapsed || this.hideSidebar)
      return;
    this.clearSidebarAnimationTimer();
    if (this.prefersReducedMotion()) {
      this.sidebarAnimating = null;
      this.sidebarCollapsed = true;
      return;
    }
    this.sidebarAnimating = 'collapsing';
    this.sidebarAnimationTimer = window.setTimeout(() => {
      this.sidebarAnimationTimer = null;
      this.sidebarAnimating = null;
      this.sidebarCollapsed = true;
    }, SIDEBAR_ANIMATION_MS);
  }

  // Animated expand: render the sidebar in its closed-column state first,
  // then release it next frame so the column visibly grows open.
  private expandSidebar(): void {
    if (!this.sidebarCollapsed) return;
    this.clearSidebarAnimationTimer();
    this.sidebarCollapsed = false;
    if (this.prefersReducedMotion()) {
      this.sidebarAnimating = null;
      return;
    }
    this.sidebarAnimating = 'expanding';
    // Two frames: one to paint the closed state, one to start the transition.
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        if (this.sidebarAnimating === 'expanding') {
          this.sidebarAnimating = null;
        }
      });
    });
  }

  private async selectSession(
    sessionId: string,
    options: { force?: boolean; userInitiated?: boolean; turnId?: string } = {}
  ): Promise<void> {
    const started = performance.now();
    if (
      sessionId === this.activeSessionId &&
      !options.force &&
      !options.turnId
    ) {
      // Re-clicking the already-active session still expresses "inspect this"
      // intent, so it may collapse the list even though nothing reloads.
      if (options.userInitiated) {
        this.collapseSidebar();
        this.dispatchEvent(
          new CustomEvent('session-selected', {
            detail: { sessionId, userInitiated: true },
            bubbles: true,
            composed: true,
          })
        );
      }
      return;
    }
    this.pinnedSessionError = null;
    if (options.userInitiated) {
      this.focusTurnId = options.turnId ?? null;
      this.focusArtifactId = null;
      ++this.pinnedSessionRequest;
      this.pinnedSessionPending = null;
      this.selectedSessionId = sessionId;
    }
    this.activeSessionId = sessionId;
    // Only a USER selection hands the list's column to the transcript.
    // Auto-selection on load must leave the list visible: the operator has
    // not chosen anything yet, and hiding the list would make the page feel
    // like a single-session view.
    if (options.userInitiated) this.collapseSidebar();
    // Deep links can land straight in optimize mode; resume any persisted
    // in-flight analysis job for the newly active session.
    if (this.replayMode === 'optimize') {
      this.maybeResumeOptimizationJob(sessionId);
    }
    this.browserStepViewerIndex = -1;
    this.artifactViewerIndex = -1;
    this.selectedRecordingId = '';
    this.recordingActivityId = null;
    this.artifactKindFilter = null;
    this.highlightedArtifactId = null;
    // A later link to an artifact of this or another session lands again.
    this.landedArtifactId = null;
    this.dispatchEvent(
      new CustomEvent('session-selected', {
        detail: { sessionId, userInitiated: !!options.userInitiated },
        bubbles: true,
        composed: true,
      })
    );
    const session = this.activeSession;
    if (!session || !session.canLoadEvents) return;
    if (!options.force && !options.turnId && this.loadedEvents[sessionId]) {
      return;
    }
    this.loadingSessionId = sessionId;
    // Approvals are read alongside the timeline, not after it: the first thing
    // an operator checks on a live session is whether it is blocked, and
    // waiting for the event page first would make that answer arrive late.
    void this.loadApprovalsForSession(sessionId);
    // A search landing must report an unavailable target; an unfocused
    // replay can still render gateway events when the activity read fails.
    const focusRequested = this.focusTurnId;
    this.loadingTurnId = focusRequested;
    if (focusRequested) this.follow.pause();
    const readSeq = ++this.activityReadSeq;
    try {
      const [events, activity] = await Promise.all([
        getRuntimeSessionGatewayEvents(sessionId, {
          limit: TURN_PAGE_SIZE,
          offset: 0,
          around: focusRequested,
          historyWindow: TURN_HISTORY_WINDOW,
          // Every call replays the whole conversation; the page carries each
          // message once (1.7 MB -> about 150 KB on a long session, #1586).
          history: 'delta',
        }),
        getAccountRuntimeSessionActivityTimeline(sessionId, {
          around: focusRequested,
        }).catch((error: unknown) => {
          if (isHistoryUnavailable(error)) return error;
          if (focusRequested) throw error;
          return { items: [] as RuntimeSessionActivityItem[], has_more: false };
        }),
      ]);
      if (
        readSeq !== this.activityReadSeq ||
        this.activeSessionId !== sessionId
      )
        return;
      if (focusRequested !== this.focusTurnId) {
        void this.selectSession(sessionId, { force: true });
        return;
      }
      if (isHistoryUnavailable(activity)) {
        // Say what the server said instead of drawing an empty replay.
        this.error = activity.message;
        // Opening a session older than the window is the person asking to
        // see older, which is the user action the upgrade modal exists for.
        // Auto-selection on load is not, and stays silent.
        if (options.userInitiated) requestHistoryUpgrade();
        return;
      }
      this.loadedEvents = {
        ...this.loadedEvents,
        [sessionId]: this.sortEventsDescending(events.logs || []),
      };
      this.loadedEventPages = {
        ...this.loadedEventPages,
        [sessionId]: {
          nextOffset:
            events.pagination?.next_offset ??
            ((events.logs || []).length >= TURN_PAGE_SIZE
              ? (events.logs || []).length
              : null),
          total: events.pagination?.total ?? null,
          hasMore:
            events.pagination?.has_more ??
            (events.logs || []).length >= TURN_PAGE_SIZE,
        },
      };
      this.loadedActivity = {
        ...this.loadedActivity,
        [sessionId]: activity.items || [],
      };
      this.rememberActivityPage(sessionId, activity);
      void this.loadArtifacts(sessionId);
      if (activity.items?.length || events.logs?.length) {
        void this.measureReaderReady(readSeq, started);
      }
    } catch (error) {
      if (
        readSeq !== this.activityReadSeq ||
        this.activeSessionId !== sessionId
      )
        return;
      console.error('Failed to load selected session:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load session replay';
    } finally {
      if (readSeq === this.activityReadSeq) this.loadingSessionId = null;
    }
  }

  private async measureReaderReady(
    sequence: number,
    started: number
  ): Promise<void> {
    await this.updateComplete;
    const host = this.timelineHost as LitElement | null;
    if (!host) return;
    await host.updateComplete;
    if (
      sequence === this.activityReadSeq &&
      host.isConnected &&
      host === this.timelineHost
    )
      measureSession('reader', started, {
        scope:
          this.scope === 'managed_agent'
            ? 'agent'
            : this.scope === 'account'
              ? 'account'
              : 'scoped',
      });
  }

  private sortEventsDescending(events: FlowGatewayEvent[]): FlowGatewayEvent[] {
    return [...events].sort(
      (left, right) =>
        parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime() -
        parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime()
    );
  }

  private mergeEvents(
    currentEvents: FlowGatewayEvent[],
    nextEvents: FlowGatewayEvent[]
  ): FlowGatewayEvent[] {
    const byId = new Map<string, FlowGatewayEvent>();
    for (const event of [...currentEvents, ...nextEvents]) {
      byId.set(event.id, event);
    }
    return this.sortEventsDescending(Array.from(byId.values()));
  }

  /** Extend the focused window without losing its older continuation. */
  private async loadNewerActivity(sessionId: string): Promise<void> {
    const page = this.loadedActivityPages[sessionId];
    if (
      !page?.hasNewer ||
      !page.nextAfter ||
      this.loadingMoreEventsForSessionId
    )
      return;
    this.loadingMoreEventsForSessionId = sessionId;
    const seq = this.activityReadSeq;
    try {
      const activity = await getAccountRuntimeSessionActivityTimeline(
        sessionId,
        {
          after: page.nextAfter,
        }
      );
      if (seq !== this.activityReadSeq || this.activeSessionId !== sessionId)
        return;
      this.mergeActivity(sessionId, activity.items);
      this.rememberActivityPage(sessionId, activity, 'newer');
    } catch (error) {
      console.error('Failed to load newer session activity:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load newer activity';
    } finally {
      this.loadingMoreEventsForSessionId = null;
    }
  }

  private mergeActivity(
    sessionId: string,
    items: RuntimeSessionActivityItem[]
  ): void {
    this.loadedActivity = {
      ...this.loadedActivity,
      [sessionId]: [
        ...new Map(
          [...(this.loadedActivity[sessionId] ?? []), ...items].map((row) => [
            row.activity_id || `${row.activity_type}:${row.timestamp}`,
            row,
          ])
        ).values(),
      ],
    };
  }

  private async loadMoreEvents(sessionId: string): Promise<void> {
    if (this.loadingMoreEventsForSessionId === sessionId) return;
    const page = this.loadedEventPages[sessionId];
    const activityPage = this.loadedActivityPages[sessionId];
    if ((!page?.hasMore || page.nextOffset === null) && !activityPage?.hasMore)
      return;
    this.loadingMoreEventsForSessionId = sessionId;
    const seq = this.activityReadSeq;
    try {
      if (activityPage?.hasMore && activityPage.nextBefore) {
        const activity = await getAccountRuntimeSessionActivityTimeline(
          sessionId,
          { before: activityPage.nextBefore }
        );
        if (seq !== this.activityReadSeq || this.activeSessionId !== sessionId)
          return;
        this.mergeActivity(sessionId, activity.items);
        this.rememberActivityPage(sessionId, activity, 'older');
      }
      if (!page?.hasMore || page.nextOffset === null) return;
      const events = await getRuntimeSessionGatewayEvents(sessionId, {
        limit: TURN_PAGE_SIZE,
        offset: page.nextOffset,
        history: 'delta',
        historyWindow: TURN_HISTORY_WINDOW,
      });
      this.loadedEvents = {
        ...this.loadedEvents,
        [sessionId]: this.mergeEvents(
          this.loadedEvents[sessionId] || [],
          events.logs || []
        ),
      };
      this.loadedEventPages = {
        ...this.loadedEventPages,
        [sessionId]: {
          nextOffset: events.pagination?.next_offset ?? null,
          total: events.pagination?.total ?? page.total,
          hasMore: events.pagination?.has_more ?? false,
        },
      };
    } catch (error) {
      console.error('Failed to load more session events:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to load more events';
    } finally {
      this.loadingMoreEventsForSessionId = null;
    }
  }

  private async loadSessionRequests(
    sessionId: string,
    options: { reset?: boolean; failedOnly?: boolean; eventIds?: string[] } = {}
  ): Promise<void> {
    if (this.loadingRequestsForSessionId === sessionId && !options.reset)
      return;
    const failedOnly = options.failedOnly ?? this.requestsFailedOnly;
    const existing = options.reset ? [] : this.loadedRequests[sessionId] || [];
    const offset = options.reset ? 0 : existing.length;
    this.loadingRequestsForSessionId = sessionId;
    try {
      const response = await getRuntimeSessionRequests(sessionId, {
        limit: EVENT_PAGE_SIZE,
        offset,
        failedOnly,
        eventIds: options.eventIds,
      });
      this.loadedRequests = {
        ...this.loadedRequests,
        [sessionId]: [...existing, ...(response.items || [])],
      };
      this.loadedRequestPages = {
        ...this.loadedRequestPages,
        [sessionId]: {
          nextOffset: response.next_offset,
          total: response.total,
          hasMore: response.has_more,
        },
      };
      this.requestFailedCount = {
        ...this.requestFailedCount,
        [sessionId]: response.failed_count,
      };
      this.requestSubscriptionUsage = {
        ...this.requestSubscriptionUsage,
        [sessionId]: response.subscription_usage ?? null,
      };
      this.requestCacheSummary = {
        ...this.requestCacheSummary,
        [sessionId]: response.cache_summary,
      };
    } catch (error) {
      console.error('Failed to load session requests:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to load requests';
    } finally {
      this.loadingRequestsForSessionId = null;
    }
  }

  private async openRequestsView(options: {
    failedOnly?: boolean;
    eventIds?: string[];
  }): Promise<void> {
    if (!this.activeSessionId) return;
    this.requestsFailedOnly = Boolean(options.failedOnly);
    this.requestsView = true;
    await this.loadSessionRequests(this.activeSessionId, {
      reset: true,
      failedOnly: options.failedOnly,
      eventIds: options.eventIds,
    });
  }

  private async setRequestsFailedOnly(failedOnly: boolean): Promise<void> {
    if (!this.activeSessionId) return;
    this.requestsFailedOnly = failedOnly;
    await this.loadSessionRequests(this.activeSessionId, {
      reset: true,
      failedOnly,
    });
  }

  private async submitBudgetForActiveSession(): Promise<void> {
    const session = this.budgetDialogSession;
    if (!session || this.budgetDialogBusy) return;
    const raw = (session.raw || {}) as Record<string, unknown>;
    const subjectType =
      (raw.runtime_principal_type as string) === 'managed_agents'
        ? 'managed_agents'
        : (raw.runtime_principal_type as string) || 'account';
    const subjectId = (raw.runtime_principal_id as string) || null;
    this.budgetDialogBusy = true;
    this.budgetDialogResult = null;
    try {
      await createBudgetPolicy({
        subject_type: subjectId ? subjectType : 'account',
        subject_id: subjectId,
        model_alias: null,
        period: this.budgetDialogPeriod,
        hard_limit_usd: Number(this.budgetDialogLimit) || 0,
        soft_limit_usd: null,
        notify_on_soft: false,
        notify_on_hard: true,
        notification_user_ids: null,
        notification_team_ids: null,
        notification_emails: null,
      });
      this.budgetDialogResult = 'Budget created for this agent.';
    } catch (error) {
      this.budgetDialogResult =
        error instanceof Error ? error.message : 'Failed to create budget';
    } finally {
      this.budgetDialogBusy = false;
    }
  }

  private async loadReplayMetadata(sessionId: string): Promise<void> {
    if (
      this.loadedReplayMetadata[sessionId] ||
      this.loadingReplayMetadataForSessionId === sessionId
    ) {
      return;
    }
    this.loadingReplayMetadataForSessionId = sessionId;
    try {
      const events = await getRuntimeSessionGatewayEvents(sessionId, {
        limit: REPLAY_METADATA_LIMIT,
        offset: 0,
        metadataOnly: true,
      });
      this.loadedReplayMetadata = {
        ...this.loadedReplayMetadata,
        [sessionId]: this.sortEventsDescending(events.logs || []),
      };
    } catch (error) {
      console.error('Failed to load replay metadata:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to load replay metadata';
    } finally {
      this.loadingReplayMetadataForSessionId = null;
    }
  }

  /**
   * Load the sessions similar to one the operator asked about.
   *
   * Only ever called from the panel opening, never from selecting a session:
   * this is a side question, and a session nobody asked about should not cost
   * a vector query. A failure here is confined to the panel rather than
   * raised into the observer's own error banner, because the replay beside it
   * is still fine.
   */
  private async loadSimilarSessions(sessionId: string): Promise<void> {
    if (
      this.loadedSimilarSessions[sessionId] ||
      this.loadingSimilarForSessionId === sessionId
    ) {
      return;
    }
    this.loadingSimilarForSessionId = sessionId;
    this.similarSessionsError = '';
    try {
      const response = await getSimilarSessions(sessionId);
      this.loadedSimilarSessions = {
        ...this.loadedSimilarSessions,
        [sessionId]: response,
      };
    } catch (error) {
      console.error('Failed to load similar sessions:', error);
      this.similarSessionsError =
        error instanceof Error
          ? error.message
          : 'Failed to load similar sessions';
    } finally {
      this.loadingSimilarForSessionId = null;
    }
  }

  /**
   * Open a similar session in place when this observer already holds it.
   *
   * Returns true when it was handled here, so the panel can stop the link
   * from navigating. A session this observer does not list (an older one, or
   * one outside the current scope) is left to the link.
   */
  private openSimilarSession(sessionId: string): boolean {
    if (!sessionId) return false;
    const known = this.observedSessions.some(
      (session) => session.id === sessionId
    );
    if (!known) return false;
    void this.selectSession(sessionId, { userInitiated: true });
    return true;
  }

  private async loadSessionOptimization(
    sessionId: string,
    options: {
      regenerate?: boolean;
      modelId?: string | null;
      eventIds?: string[];
      sourceKinds?: string[];
      fromIndex?: number;
      toIndex?: number;
      cacheOnly?: boolean;
    } = {}
  ): Promise<void> {
    if (!options.regenerate && this.loadedOptimizations[sessionId]) return;
    if (this.loadingOptimizationForSessionId === sessionId) return;
    this.loadingOptimizationForSessionId = sessionId;
    try {
      const optimization = await optimizeRuntimeSession(sessionId, options);
      // A cache-only miss means nothing was generated before, leave the
      // session unloaded so the panel shows the "generate" prompt instead of an
      // empty-suggestions state.
      if (optimization.cache_miss) return;
      this.loadedOptimizations = {
        ...this.loadedOptimizations,
        [sessionId]: optimization,
      };
    } catch (error) {
      console.info('Using local session optimization fallback:', error);
    } finally {
      this.loadingOptimizationForSessionId = null;
    }
  }

  private setOptimizationJobState(
    sessionId: string,
    state: 'analyzing' | 'failed' | null
  ): void {
    if (state === null) {
      const { [sessionId]: _dropped, ...rest } = this.optimizationJobStates;
      this.optimizationJobStates = rest;
      return;
    }
    this.optimizationJobStates = {
      ...this.optimizationJobStates,
      [sessionId]: state,
    };
  }

  private clearOptimizationJobPollTimer(sessionId: string): void {
    const timer = this.optimizationJobPollTimers[sessionId];
    if (timer !== undefined) {
      window.clearTimeout(timer);
      delete this.optimizationJobPollTimers[sessionId];
    }
  }

  /**
   * Submit the async analysis job for one session and start polling it.
   * The backend is idempotent for active jobs, so re-submitting (double
   * click, retry racing an active job) converges on the same run.
   */
  private async startOptimizationJob(
    sessionId: string,
    options: OptimizationJobRequestOptions = {}
  ): Promise<void> {
    if (this.optimizationJobStates[sessionId] === 'analyzing') return;
    this.optimizationJobOptions[sessionId] = options;
    this.setOptimizationJobState(sessionId, 'analyzing');
    try {
      const job = await submitRuntimeSessionOptimizationJob(sessionId, options);
      storeOptimizationJobId(sessionId, job.job_id);
      this.scheduleOptimizationJobPoll(sessionId, job.job_id, 0);
    } catch (error) {
      console.info('Failed to submit optimization job:', error);
      this.setOptimizationJobState(sessionId, 'failed');
    }
  }

  private scheduleOptimizationJobPoll(
    sessionId: string,
    jobId: string,
    delayMs: number = OPTIMIZE_JOB_POLL_INTERVAL_MS
  ): void {
    this.clearOptimizationJobPollTimer(sessionId);
    this.optimizationJobPollTimers[sessionId] = window.setTimeout(() => {
      void this.pollOptimizationJob(sessionId, jobId);
    }, delayMs);
  }

  private async pollOptimizationJob(
    sessionId: string,
    jobId: string
  ): Promise<void> {
    try {
      const job = await getRuntimeSessionOptimizationJob(sessionId, jobId);
      if (job.status === 'succeeded') {
        if (job.result) {
          this.loadedOptimizations = {
            ...this.loadedOptimizations,
            [sessionId]: job.result,
          };
        }
        clearStoredOptimizationJobId(sessionId);
        this.setOptimizationJobState(sessionId, null);
        return;
      }
      if (job.status === 'failed') {
        clearStoredOptimizationJobId(sessionId);
        this.setOptimizationJobState(sessionId, 'failed');
        return;
      }
    } catch (error) {
      // A 404 means the job is gone for good (pruned, or a stale stored id);
      // anything else is transient (network blip) and polling continues.
      if (error instanceof Error && error.message.includes('(404)')) {
        clearStoredOptimizationJobId(sessionId);
        this.setOptimizationJobState(sessionId, 'failed');
        return;
      }
      console.info('Optimization job poll failed; retrying:', error);
    }
    this.scheduleOptimizationJobPoll(sessionId, jobId);
  }

  /**
   * Reload-resume: when a persisted active job exists for this session,
   * resume polling it (rendering the analyzing state) instead of showing
   * the trigger controls again.
   */
  private maybeResumeOptimizationJob(sessionId: string | null): void {
    if (!sessionId || this.optimizationJobStates[sessionId]) return;
    const jobId = readStoredOptimizationJobId(sessionId);
    if (!jobId) return;
    this.setOptimizationJobState(sessionId, 'analyzing');
    this.scheduleOptimizationJobPoll(sessionId, jobId, 0);
  }

  /** Retry after a failed analysis: submit a fresh job with the same options. */
  private retryOptimizationJob(): void {
    if (!this.activeSessionId) return;
    const sessionId = this.activeSessionId;
    this.setOptimizationJobState(sessionId, null);
    void this.startOptimizationJob(
      sessionId,
      this.optimizationJobOptions[sessionId] || {}
    );
  }

  private aiModelsRequest: Promise<void> | null = null;
  private aiModelsLoaded = false;
  @state() private aiModelsLoading = false;

  private loadAIModels(): Promise<void> {
    if (this.aiModelsLoaded) return Promise.resolve();
    if (this.aiModelsRequest) return this.aiModelsRequest;
    this.aiModelsLoading = true;
    const request = (async () => {
      try {
        this.aiModels = (await getAIModels()).filter(
          (model) => (model.model_kind || 'llm') === 'llm'
        );
      } catch (error) {
        console.info('Unable to load optimization model choices:', error);
        this.aiModels = [];
      } finally {
        this.aiModelsLoading = false;
        this.aiModelsLoaded = true;
        this.aiModelsRequest = null;
      }
    })();
    this.aiModelsRequest = request;
    return request;
  }

  private getActiveOptimizationSuggestions() {
    const optimization = this.activeSessionId
      ? this.loadedOptimizations[this.activeSessionId]
      : null;
    if (!optimization || !Array.isArray(optimization.suggestions)) return null;
    return optimization.suggestions.map((suggestion) => ({
      id: suggestion.id,
      title: suggestion.title,
      description: suggestion.description,
      expectedSavingsTokens: suggestion.expected_savings_tokens,
      expectedSavingsUsd: suggestion.expected_savings_usd,
      confidence: suggestion.confidence as 'low' | 'medium' | 'high',
      actionLabel: suggestion.action_label,
      evidence: suggestion.evidence,
      evidenceEventIds: suggestion.evidence_event_ids || [],
      action: suggestion.action || null,
    }));
  }

  private async loadOptimizationActions(sessionId: string): Promise<void> {
    try {
      const response = await listRuntimeSessionOptimizationActions(sessionId);
      this.loadedOptimizationActions = {
        ...this.loadedOptimizationActions,
        [sessionId]: response.items || [],
      };
    } catch (error) {
      console.info('Unable to load applied optimization actions:', error);
    }
  }

  private async applyOptimizationSuggestion(detail: {
    suggestionId: string;
    suggestionTitle?: string | null;
    action: { type: string; params: Record<string, unknown> };
  }): Promise<void> {
    if (!this.activeSessionId || this.applyingOptimizationSuggestionId) return;
    const sessionId = this.activeSessionId;
    this.applyingOptimizationSuggestionId = detail.suggestionId;
    try {
      const applied = await applyRuntimeSessionOptimization(sessionId, {
        suggestionId: detail.suggestionId,
        suggestionTitle: detail.suggestionTitle,
        action: detail.action,
      });
      this.loadedOptimizationActions = {
        ...this.loadedOptimizationActions,
        [sessionId]: [
          applied,
          ...(this.loadedOptimizationActions[sessionId] || []).filter(
            (item) => item.id !== applied.id
          ),
        ],
      };
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to apply optimization action';
    } finally {
      this.applyingOptimizationSuggestionId = null;
    }
  }

  private async loadEventDetail(eventId: string): Promise<void> {
    if (!this.activeSessionId || this.loadedEventDetails[eventId]) return;
    const nextLoading = new Set(this.loadingEventDetails);
    nextLoading.add(eventId);
    this.loadingEventDetails = nextLoading;
    try {
      const detail = await getRuntimeSessionGatewayEventDetail(
        this.activeSessionId,
        eventId
      );
      this.loadedEventDetails = {
        ...this.loadedEventDetails,
        [eventId]: detail,
      };
    } catch (error) {
      console.error('Failed to load event detail:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to load event detail';
    } finally {
      const done = new Set(this.loadingEventDetails);
      done.delete(eventId);
      this.loadingEventDetails = done;
    }
  }

  private async loadInteractionSummary(eventId: string): Promise<void> {
    if (!this.activeSessionId || this.loadedInteractionSummaries[eventId])
      return;
    const nextLoading = new Set(this.loadingInteractionSummaries);
    nextLoading.add(eventId);
    this.loadingInteractionSummaries = nextLoading;
    try {
      const summary = await summarizeRuntimeSessionGatewayEvent(
        this.activeSessionId,
        eventId
      );
      this.loadedInteractionSummaries = {
        ...this.loadedInteractionSummaries,
        [eventId]: summary,
      };
    } catch (error) {
      console.error('Failed to summarize interaction:', error);
      this.error =
        error instanceof Error
          ? error.message
          : 'Failed to summarize interaction';
    } finally {
      const done = new Set(this.loadingInteractionSummaries);
      done.delete(eventId);
      this.loadingInteractionSummaries = done;
    }
  }

  /** Whether the active session is a runner-hosted session still running. */
  private isLiveRunnerSession(session: ObservedSession | null): boolean {
    return Boolean(
      session &&
      session.sourceType === 'runner_session' &&
      isUuid(session.id) &&
      !this.isSessionEnded(session)
    );
  }

  /**
   * Stop the runner-hosted session: graceful first, and a second press while
   * it is stopping offers to kill the harness.
   */
  private async stopActiveRunnerSession(): Promise<void> {
    const session = this.activeSession;
    if (!session || !this.isLiveRunnerSession(session)) return;
    const kill = this.stoppingRunnerSessions.has(session.id);
    try {
      const done = await confirmStopRunner(
        { id: session.id, title: session.title, source: session.sourceType },
        kill
      );
      if (!done) return;
      this.stoppingRunnerSessions = new Set([
        ...this.stoppingRunnerSessions,
        session.id,
      ]);
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Failed to stop the session';
    }
  }

  private async endActiveSession(): Promise<void> {
    if (!this.activeSession || !this.activeSession.canLoadEvents) return;
    const { id, title, sourceType } = this.activeSession;
    try {
      const done = await confirmEndSession(
        { id, title, source: sourceType },
        'Ended from session observer'
      );
      if (!done) return;
      showToast(
        done.message,
        done.done === 'ended' && done.agent ? 'warning' : 'success'
      );
      await this.loadSessions({ preserveSelection: true });
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Failed to end session';
    }
  }

  private toggleSummaries(): void {
    if (!this.summarizeVisibleContent) {
      const acknowledged =
        localStorage.getItem(
          'preloop.sessionObserver.summarizeCostAcknowledged'
        ) === 'true';
      if (!acknowledged) {
        const accepted = window.confirm(
          'Summarizing replay content may use your account default model and incur model costs as you browse or replay long messages. Continue?'
        );
        if (!accepted) return;
        localStorage.setItem(
          'preloop.sessionObserver.summarizeCostAcknowledged',
          'true'
        );
      }
    }
    this.summarizeVisibleContent = !this.summarizeVisibleContent;
  }

  private get activeSession(): ObservedSession | null {
    const session = this.observedSessions.find(
      (row) => row.id === this.activeSessionId
    );
    return session && this.restricted
      ? withoutSessionCost(session)
      : (session ?? null);
  }

  private get filteredSessions(): ObservedSession[] {
    const query = this.searchQuery.trim().toLowerCase();
    const rows = !query
      ? this.observedSessions
      : (this.foundSessions ??
        this.observedSessions.filter((row) =>
          row.title.toLowerCase().includes(query)
        ));
    return this.restricted ? rows.map(withoutSessionCost) : rows;
  }

  private get activeEvents(): FlowGatewayEvent[] {
    const events = this.activeSessionId
      ? (this.loadedEvents[this.activeSessionId] ?? [])
      : [];
    return this.hideActiveCost ? events.map(withoutEventCost) : events;
  }

  private get activeTimelineEvents(): FlowGatewayEvent[] {
    const events = this.activeSessionId
      ? (this.loadedReplayMetadata[this.activeSessionId] ?? [])
      : [];
    return this.hideActiveCost ? events.map(withoutEventCost) : events;
  }

  private get activeActivity(): RuntimeSessionActivityItem[] {
    const activity = this.activeSessionId
      ? (this.loadedActivity[this.activeSessionId] ?? [])
      : [];
    return this.hideActiveCost
      ? activity.map((item) => ({
          ...item,
          estimated_cost: null,
          metadata: item.metadata && withoutCostMetadata(item.metadata),
        }))
      : activity;
  }

  /**
   * Approvals raised by the ACTIVE session only.
   *
   * The account-wide list is deliberately not reused here: showing another
   * session's pending ask under this conversation would send the operator to
   * a decision that has nothing to do with what they are watching. The server
   * scopes the query by session and ANDs it with the caller's account.
   */
  private get activePendingApprovals(): Array<{
    id: string;
    status: string;
    requested_at?: string;
  }> {
    return this.activeSessionId
      ? this.loadedApprovals[this.activeSessionId] || []
      : [];
  }

  /**
   * Load the session's artifact descriptors for the header count and the
   * row details the timeline metadata lacks (sha256, lineage, availability).
   * A failure leaves the rows on their timeline metadata alone.
   */
  private async loadArtifacts(sessionId: string): Promise<void> {
    try {
      const { items, truncated } = await listRuntimeSessionArtifacts(sessionId);
      const byId: Record<string, RuntimeSessionArtifactDescriptor> = {};
      for (const item of items) byId[item.id] = item;
      this.loadedArtifacts = {
        ...this.loadedArtifacts,
        [sessionId]: { byId, truncated },
      };
      if (
        this.enabledFeatures.syncedRecordingPlayer &&
        items.some(
          (item) => item.kind === 'recording' || item.kind === 'screencast'
        )
      ) {
        try {
          const sync = await getRuntimeSessionMediaSync(sessionId);
          this.loadedMediaSync = { ...this.loadedMediaSync, [sessionId]: sync };
        } catch {
          this.loadedMediaSync = {
            ...this.loadedMediaSync,
            [sessionId]: { recordings: [] },
          };
        }
      }
    } catch (error) {
      console.warn('Could not list session artifacts:', error);
    }
    if (sessionId === this.activeSessionId) void this.landOnFocusArtifact();
  }

  private get activeArtifacts(): Record<
    string,
    RuntimeSessionArtifactDescriptor
  > {
    return this.activeSessionId
      ? this.loadedArtifacts[this.activeSessionId]?.byId || {}
      : {};
  }

  /** Artifact rows of the active session, in time order. */
  private get activeArtifactRows(): RuntimeSessionActivityItem[] {
    return this.activeActivity
      .filter((item) => isArtifactRow(item) && artifactRowMetadata(item))
      .sort(
        (left, right) =>
          parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime() -
          parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime()
      );
  }

  /**
   * Header counts per kind group: from the artifact list when it loaded,
   * which also counts artifacts attached to browser steps, else from the
   * timeline rows.
   */
  private get activeArtifactCounts(): Partial<
    Record<ArtifactKindGroup, number>
  > {
    const counts: Partial<Record<ArtifactKindGroup, number>> = {};
    const listed = this.activeSessionId
      ? this.loadedArtifacts[this.activeSessionId]
      : undefined;
    const groups = listed
      ? Object.values(listed.byId).map((item) =>
          artifactKindGroup(item.kind, item.content_type)
        )
      : this.activeArtifactRows.map(
          (item) => artifactView(item, null)?.group || 'other'
        );
    for (const group of groups) counts[group] = (counts[group] || 0) + 1;
    return counts;
  }

  /** Image artifact rows the shared viewer can page through. */
  private get activeImageArtifacts() {
    const byId = this.activeArtifacts;
    return this.activeArtifactRows
      .map((item) => artifactView(item, byId[artifactRowMetadata(item)!.id]))
      .filter((view) => view?.group === 'screenshot')
      .map((view) => ({
        key: view!.id,
        artifactId: view!.id,
        availability: view!.availability,
        title: view!.name,
        caption: view!.kind,
      }));
  }

  private openArtifactViewer(artifactId: string): void {
    const index = this.activeImageArtifacts.findIndex(
      (image) => image.artifactId === artifactId
    );
    if (index >= 0) this.artifactViewerIndex = index;
  }

  /** The element that shows the timeline in the current mode. */
  private get timelineHost():
    (Element & { scrollToArtifact?: (id: string) => boolean }) | null {
    if (this.requestsView) return null;
    const selector =
      this.replayMode === 'conversation'
        ? 'session-chat-view'
        : 'session-replay-panel';
    return this.renderRoot.querySelector(selector);
  }

  /** Scroll to an artifact row and highlight it; false if it is not shown. */
  private async scrollToArtifact(artifactId: string): Promise<boolean> {
    if (
      this.artifactKindFilter &&
      artifactKindGroup(this.activeArtifacts[artifactId]?.kind) !==
        this.artifactKindFilter
    ) {
      this.artifactKindFilter = null;
    }
    this.highlightedArtifactId = artifactId;
    await this.updateComplete;
    const host = this.timelineHost as
      (LitElement & { scrollToArtifact?: (id: string) => boolean }) | null;
    if (host && 'updateComplete' in host) await host.updateComplete;
    return Boolean(host?.scrollToArtifact?.(artifactId));
  }

  private async landOnFocusArtifact(): Promise<void> {
    const id = this.focusArtifactId;
    if (!id || this.landedArtifactId === id) return;
    const present = this.activeArtifactRows.some(
      (item) => artifactRowMetadata(item)?.id === id
    );
    if (!present) return;
    this.landedArtifactId = id;
    await this.scrollToArtifact(id);
  }

  /**
   * Open a session picked in the list; an artifact icon also applies the
   * header kind filter, after selection has reset it.
   */
  private async openFromList(
    sessionId: string,
    artifactKind: ArtifactKindGroup | null,
    turnId?: string
  ): Promise<void> {
    await this.selectSession(sessionId, { userInitiated: true, turnId });
    if (artifactKind) this.setArtifactKindFilter(artifactKind);
  }

  private setArtifactKindFilter(kind: ArtifactKindGroup | null): void {
    this.artifactKindFilter = kind;
    if (!kind) return;
    // Bring the first matching row into view.
    const first = this.activeArtifactRows.find(
      (item) =>
        artifactView(item, this.activeArtifacts[artifactRowMetadata(item)!.id])
          ?.group === kind
    );
    const id = first ? artifactRowMetadata(first)?.id : null;
    if (id) {
      void this.updateComplete.then(() =>
        this.timelineHost?.scrollToArtifact?.(id)
      );
    }
  }

  private renderArtifactSummary() {
    if (!this.activeSessionId || !this.activeSession) return nothing;
    return html`<session-artifact-summary
      style="margin-bottom: var(--sl-spacing-small);"
      .counts=${this.activeArtifactCounts}
      .truncated=${
        this.loadedArtifacts[this.activeSessionId]?.truncated ?? false
      }
      .activeKind=${this.artifactKindFilter}
      @artifact-kind-filter=${(
        event: CustomEvent<{ kind: ArtifactKindGroup | null }>
      ) => this.setArtifactKindFilter(event.detail.kind)}
    ></session-artifact-summary>`;
  }

  private renderArtifactViewer() {
    const images = this.activeImageArtifacts;
    if (!images.length || !this.activeSessionId) return nothing;
    return html`<artifact-image-viewer
      .sessionId=${this.activeSessionId}
      .images=${images}
      .index=${this.artifactViewerIndex}
      @viewer-close=${() => {
        this.artifactViewerIndex = -1;
      }}
      @viewer-navigate=${(event: CustomEvent<{ index: number }>) => {
        this.artifactViewerIndex = event.detail.index;
      }}
    ></artifact-image-viewer>`;
  }

  /** Browser steps of the active session, in time order. */
  private get activeBrowserSteps(): RuntimeSessionActivityItem[] {
    return sortBrowserSteps(this.activeActivity);
  }

  private openBrowserStepViewer(key: string): void {
    const index = this.activeBrowserSteps.findIndex(
      (item) => browserStepKey(item) === key
    );
    if (index >= 0) this.browserStepViewerIndex = index;
  }

  /**
   * Scroll the timeline to one browser step. The visible timeline (Conversation
   * or Transcript) owns the row; when neither shows it, open the step in the
   * viewer so the click still lands somewhere.
   */
  private scrubToBrowserStep(key: string): void {
    const step = this.activeBrowserSteps.find(
      (item) => browserStepKey(item) === key
    );
    if (this.recordingEnabled && step?.activity_id)
      this.seekRecording(step.activity_id);
    const selector =
      this.replayMode === 'conversation'
        ? 'session-chat-view'
        : 'session-replay-panel';
    const host = this.renderRoot.querySelector(selector) as
      (Element & { scrollToBrowserStep?: (key: string) => boolean }) | null;
    if (this.requestsView || !host?.scrollToBrowserStep?.(key)) {
      this.openBrowserStepViewer(key);
    }
  }

  private renderBrowserStepStrip() {
    const steps = this.activeBrowserSteps;
    if (!steps.length || !this.activeSessionId) return nothing;
    return html`<browser-step-strip
      style="margin-bottom: var(--sl-spacing-small);"
      .steps=${steps}
      .currentActivityId=${this.recordingActivityId}
      .sessionId=${this.activeSessionId}
      @browser-step-scrub=${(event: CustomEvent<{ key: string }>) =>
        this.scrubToBrowserStep(event.detail.key)}
    ></browser-step-strip>`;
  }

  private renderBrowserStepViewer() {
    const steps = this.activeBrowserSteps;
    if (!steps.length || !this.activeSessionId) return nothing;
    return html`<artifact-image-viewer
      .sessionId=${this.activeSessionId}
      .images=${browserStepViewerImages(steps)}
      .index=${this.browserStepViewerIndex}
      @viewer-close=${() => {
        this.browserStepViewerIndex = -1;
      }}
      @viewer-navigate=${(event: CustomEvent<{ index: number }>) => {
        this.browserStepViewerIndex = event.detail.index;
      }}
    ></artifact-image-viewer>`;
  }

  private get activeEventPage(): EventPageState | null {
    return this.activeSessionId
      ? this.loadedEventPages[this.activeSessionId] || null
      : null;
  }

  private renderModes(
    tabs: PreloopSessionObserver['replayModeTabs'],
    label: string
  ) {
    return html`<div class="session-modes" role="group" aria-label=${label}>
      ${tabs.map(
        (tab) =>
          html`<button
            type="button"
            aria-pressed=${String(this.replayMode === tab.mode && !this.requestsView)}
            @click=${() => {
              this.requestsView = false;
              this.setReplayMode(tab.mode);
            }}
          >
            ${tab.icon ? html`<sl-icon aria-hidden="true" name=${tab.icon}></sl-icon>` : nothing}${tab.label}
          </button>`
      )}
    </div>`;
  }

  private get replayModeTabs(): Array<{
    mode: SessionReplayMode;
    label: string;
    icon: string | null;
  }> {
    const tabs: Array<{
      mode: SessionReplayMode;
      label: string;
      icon: string | null;
    }> = [
      // "Chat" implied you could type here. This tab reads a session; the
      // talk window is where a conversation happens.
      { mode: 'conversation', label: 'Conversation', icon: 'chat-left-text' },
      // Per model request, with cost and tokens. Conversation is the
      // terminal-ordered transcript.
      { mode: 'timeline', label: 'Requests', icon: 'list-ul' },
      { mode: 'replay', label: 'Replay', icon: 'play-circle' },
    ];
    if (this.enabledFeatures.optimization) {
      tabs.push({ mode: 'optimize', label: 'Optimize', icon: 'magic' });
    }
    return tabs;
  }

  // Reads the deep-linked replay mode. Invalid values (or 'optimize' when the
  // feature is off) fall back to defaultReplayMode so a stale link cannot open
  // an unavailable tab.
  private replayModeFromUrl(): SessionReplayMode | null {
    if (!this.syncModeToUrl) return null;
    const raw = new URLSearchParams(window.location.search).get('replay');
    if (raw === 'conversation' || raw === 'timeline' || raw === 'replay') {
      return raw;
    }
    if (raw === 'optimize' && this.enabledFeatures.optimization) return raw;
    return null;
  }

  // Mirrors the active mode into the URL so the current tab survives reloads
  // and can be shared. replaceState only: mode switches are not navigation
  // steps, and pushState would pollute the back button.
  private syncReplayModeToUrl(): void {
    if (!this.syncModeToUrl) return;
    const url = new URL(window.location.href);
    if (this.replayMode === this.defaultReplayMode) {
      // The default mode needs no marker; dropping it keeps shared URLs clean.
      url.searchParams.delete('replay');
    } else {
      url.searchParams.set('replay', this.replayMode);
    }
    window.history.replaceState(window.history.state, '', url.toString());
  }

  @state() private controlTarget: {
    sessionId: string;
    agentId: string;
  } | null = null;
  private controlLookup = 0;
  private controlKey = '';

  private clearSessionControl(): void {
    this.controlLookup++;
    this.controlKey = '';
    this.controlTarget = null;
  }

  private async checkSessionControl(): Promise<void> {
    const session = this.activeSession;
    const key = session
      ? JSON.stringify([
          session.id,
          session.agentId,
          session.sourceType,
          session.endedAt,
          session.status,
        ])
      : '';
    if (this.controlKey === key) return;
    this.clearSessionControl();
    this.controlKey = key;
    const lookup = this.controlLookup;
    if (
      !session?.agentId ||
      !/^[a-zA-Z0-9_-]+$/.test(session.agentId) ||
      session.sourceType === 'runner_session' ||
      !session.canLoadEvents ||
      this.isSessionEnded(session)
    )
      return;
    const agentId = session.agentId;
    try {
      const profile = await getUserProfile();
      if (
        !profile ||
        !hasPermission(profile.permissions, 'control_managed_agent') ||
        lookup !== this.controlLookup ||
        !this.isConnected
      )
        return;
      const [control, { agent }] = await Promise.all([
        getRuntimeSessionControl(session.id),
        getAccountAgent(agentId, { include: [], lightweight: true }),
      ]);
      if (
        lookup !== this.controlLookup ||
        !this.isConnected ||
        control.mode !== 'command' ||
        control.delivery_preview?.state === 'unavailable' ||
        control.delivery === 'note' ||
        control.runtime_session_id !== session.id ||
        control.managed_agent_id !== agentId ||
        agent.id !== agentId ||
        !getAgentControlState(agent).online
      )
        return;
      this.controlTarget = { sessionId: session.id, agentId };
    } catch {
      // Unavailable control metadata leaves the replay read-only.
    }
  }

  updated(changed: Map<string | number | symbol, unknown>): void {
    void this.loadSummarySetting();
    // Scrolling away in one view says nothing about the next one.
    if (changed.has('replayMode') && this.follow.away) this.follow.resume();
    // Live mounts this reader only when Requests is selected.
    if (
      this.caseMode === 'live' &&
      this.activeSessionId &&
      (changed.has('activeSessionId') || changed.has('caseMode'))
    )
      void this.openRequestsView({});
    if (
      this.listDetail &&
      (changed.has('activeSessionId') || changed.has('observedSessions'))
    )
      void this.checkSessionControl();
    if (changed.has('activeSessionId') || changed.has('features')) {
      void this.refreshDesktopEndpoint();
    }
    if (changed.has('focusArtifactId')) {
      // Cleared (another session picked, or Back to a URL without it): forget
      // the last landing so returning to the same ?artifact= lands again.
      if (this.focusArtifactId) void this.landOnFocusArtifact();
      else this.landedArtifactId = null;
    }
    if (
      changed.has('focusTurnId') &&
      this.focusTurnId &&
      this.activeSessionId &&
      (this.loadingSessionId !== this.activeSessionId ||
        this.loadingTurnId !== this.focusTurnId) &&
      this.loadedActivity[this.activeSessionId]
    ) {
      // Another note linked in a session already on screen: the activity
      // read only carries an older note when it is named, so read again.
      void this.selectSession(this.activeSessionId, { force: true });
    }
  }

  private setReplayMode(mode: SessionReplayMode): void {
    if (this.replayMode === mode) return;
    this.replayMode = mode;
    this.syncReplayModeToUrl();
    if (mode === 'optimize') {
      void this.loadAIModels();
      // Opening the drawer retires the first-use hint for good.
      this.dismissOptimizeHint();
    }
    if (mode === 'replay' && this.activeSessionId) {
      void this.loadReplayMetadata(this.activeSessionId);
    }
    if (mode === 'optimize' && this.activeSessionId) {
      void this.loadOptimizationActions(this.activeSessionId);
      // A persisted in-flight job (e.g. page reload mid-analysis) resumes
      // polling and renders the analyzing state instead of the trigger.
      this.maybeResumeOptimizationJob(this.activeSessionId);
      // Surface previously generated suggestions on open (cache-only: no
      // generation on a miss).
      void this.loadSessionOptimization(this.activeSessionId, {
        cacheOnly: true,
      });
    }
  }

  private dismissOptimizeHint(): void {
    if (this.optimizeHintDismissed) return;
    this.optimizeHintDismissed = true;
    try {
      localStorage.setItem(OPTIMIZE_HINT_DISMISSED_KEY, 'true');
    } catch {
      // Privacy modes / missing storage: keep the in-memory dismiss only.
    }
  }

  /**
   * First-use hint for Optimize: a single info bar under the tab strip,
   * rendered once per user, only when the active session has real ledger
   * numbers to show (never invented) and the drawer was never opened.
   */
  private renderOptimizeHint() {
    if (this.optimizeHintDismissed) return nothing;
    if (!this.enabledFeatures.optimization) return nothing;
    if (this.replayMode === 'optimize') return nothing;
    const session = this.activeSession;
    if (!session || (session.totalRequests || 0) < 1) return nothing;
    const tokens = session.tokenUsage?.total_tokens || 0;
    if (tokens <= 0) return nothing;
    const cost = session.estimatedCost;
    const ledger =
      cost !== null && cost > 0
        ? `This session used ${formatNumber(tokens)} tokens (${formatCost(cost)}).`
        : `This session used ${formatNumber(tokens)} tokens.`;
    return html`
      <div class="optimize-hint" role="note">
        <div class="optimize-hint-body">
          <strong>${ledger}</strong> Optimize finds where they went and suggests
          cuts. You verify each one by replaying the session, without touching
          your agent. →
          <a
            class="optimize-hint-link"
            @click=${() => this.setReplayMode('optimize')}
            >Try Optimize</a
          >
        </div>
        <button
          class="optimize-hint-dismiss"
          type="button"
          aria-label="Dismiss"
          title="Dismiss"
          @click=${() => this.dismissOptimizeHint()}
        >
          ×
        </button>
      </div>
    `;
  }

  /**
   * Copy for the replay panel when no session is selected. With zero sessions
   * this must be a bounded static state (never a spinner): on an agent's
   * detail page it explains the first gateway call will appear here; on the
   * account-wide explorer it invites selecting a session.
   */
  private get replayEmptyText(): string {
    if (this.scope === 'managed_agent' && this.observedSessions.length === 0) {
      return 'The first gateway call from this agent will appear here.';
    }
    return 'Select a session to follow it live or replay it.';
  }

  /**
   * Chat-style transcript (P1 of the transcript redesign): only top-level
   * user prompts, responses, named tools and approvals are visible;
   * system and injected segments remain collapsed. Rendered ALONGSIDE the replay
   * panel (which is hidden, not unmounted, in this mode) so switching tabs
   * never loses the panel's expand/replay/optimize state.
   */
  private renderConversationView() {
    if (!this.activeSession) {
      if (this.replayMode !== 'conversation') return nothing;
      return html`<div class="empty">${this.replayEmptyText}</div>`;
    }
    return html`
      <session-chat-view
        style=${this.replayMode === 'conversation' ? '' : 'display:none'}
        .liveEnabled=${this.replayMode === 'conversation'}
        .sessionId=${this.activeSessionId || ''}
        .runtime=${runtimeFromSourceType(this.activeSession?.sourceType ?? null)}
        .ended=${Boolean(this.activeSession?.endedAt) || paneClosesActivity(this.activeSession)}
        .turn=${turnInfoFromSession(
          this.activeSession?.raw as Record<string, unknown> | undefined
        )}
        @session-live-reload=${() => void this.reloadActiveSession()}
        .events=${this.activeEvents}
        .eventDetails=${this.loadedEventDetails}
        @session-event-detail-requested=${(event: CustomEvent) =>
          void this.loadEventDetail(event.detail.eventId)}
        .activity=${this.activeActivity}
        .focusTurnId=${this.focusTurnId}
        .pendingApprovals=${this.activePendingApprovals}
        .sessionEnded=${this.isSessionEnded(this.activeSession)}
        .connected=${this.realtimeConnected}
        .recordingSync=${this.recordingSync}
        .recordingEnabled=${this.recordingEnabled}
        .recordingActivityId=${this.recordingActivityId}
        .syncedRecordingPlayer=${this.enabledFeatures.syncedRecordingPlayer}
        .artifacts=${this.activeArtifacts}
        .artifactKindFilter=${this.artifactKindFilter}
        .highlightArtifactId=${this.highlightedArtifactId}
        .loading=${
          this.activeSessionId !== null &&
          this.loadingSessionId === this.activeSessionId
        }
        .hasMoreEvents=${(this.activeEventPage?.hasMore ?? false) || (this.activeSessionId ? (this.loadedActivityPages[this.activeSessionId]?.hasMore ?? false) : false)}
        .loadingMoreEvents=${
          this.loadingMoreEventsForSessionId === this.activeSessionId
        }
        .followLive=${this.follow.following}
        @session-events-page-requested=${() =>
          this.activeSessionId
            ? this.loadMoreEvents(this.activeSessionId)
            : undefined}
      ></session-chat-view>
    `;
  }

  /**
   * Steering for a runner-hosted session (#1483): the note/turn box and the
   * attach command, under the thread in every replay mode. Any other session
   * renders nothing here.
   */
  private renderRunnerSessionControls() {
    const session = this.activeSession;
    if (
      !session ||
      session.sourceType !== 'runner_session' ||
      !isUuid(session.id)
    ) {
      return nothing;
    }
    return html`<runner-session-controls
      session-id=${session.id}
      revision=${[session.status, session.lastActivityAt, session.endedAt].join('|')}
      @runner-turn-sent=${() => this.refreshAfterSend()}
      @operator-note-sent=${() => this.refreshAfterSend()}
    ></runner-session-controls>`;
  }

  /** Put the line the operator just sent on the open thread. */
  private refreshAfterSend(): void {
    if (this.activeSessionId) void this.refreshActivity(this.activeSessionId);
  }

  /**
   * A session that has finished, or has gone quiet long enough that the
   * server no longer calls it active. Nothing streams into it, so there is
   * nothing to follow and (once it has ended) nothing to end. Same rule as a
   * finished run on the execution page: it shows neither.
   *
   * A session summary is only ever `ended`, `active_now` or `idle` (models
   * crud/runtime_session.py, _row_to_summary; `recently_active` is managed
   * agent vocabulary, not session vocabulary). `active_now` means a request
   * inside the server's 10 minute window, so Follow and Pause go away while a
   * session is quiet and come back when it wakes.
   */
  /**
   * Asks the server for an online desktop endpoint linked to the active
   * session. Any failure (feature off, older server, no permission) reads as
   * "none" and keeps the button hidden.
   */
  private async refreshDesktopEndpoint(): Promise<void> {
    const sessionId = this.activeSessionId;
    const key =
      this.enabledFeatures.liveDesktop && sessionId ? sessionId : null;
    if (key === this.desktopLookupKey) return;
    this.desktopLookupKey = key;
    const lookup = ++this.desktopLookup;
    if (!key || !sessionId) {
      this.desktopEndpoint = null;
      this.desktopPanelOpen = false;
      return;
    }
    // A different session: the open panel belonged to the previous one.
    this.desktopPanelOpen = false;
    this.desktopEndpoint = null;
    const [endpoints, profile] = await Promise.all([
      listOnlineDesktopEndpoints({ runtimeSessionId: sessionId }),
      getUserProfile().catch(() => null),
    ]);
    if (lookup !== this.desktopLookup) return;
    this.desktopEndpoint = endpoints[0] ?? null;
    this.canControlDesktop = canTakeDesktopControl(profile);
    if (!this.desktopEndpoint) this.desktopPanelOpen = false;
    this.scheduleDesktopRecheck();
  }

  private clearDesktopRecheck(): void {
    if (this.desktopRecheck !== null) {
      window.clearTimeout(this.desktopRecheck);
      this.desktopRecheck = null;
    }
  }

  /**
   * Keeps the button honest while a session stays selected: a host can go
   * offline or come online mid-session. While the panel is open the viewer
   * reports a lost host itself, so the open panel is left alone.
   */
  private scheduleDesktopRecheck(): void {
    this.clearDesktopRecheck();
    if (!this.isConnected || !this.desktopLookupKey) return;
    this.desktopRecheck = window.setTimeout(
      () => void this.recheckDesktopEndpoint(),
      DESKTOP_RECHECK_MS
    );
  }

  private async recheckDesktopEndpoint(): Promise<void> {
    this.desktopRecheck = null;
    const key = this.desktopLookupKey;
    if (!key) return;
    const lookup = this.desktopLookup;
    if (!this.desktopPanelOpen) {
      const endpoints = await listOnlineDesktopEndpoints({
        runtimeSessionId: key,
      });
      if (lookup !== this.desktopLookup || key !== this.desktopLookupKey) {
        return;
      }
      if (!this.desktopPanelOpen) this.desktopEndpoint = endpoints[0] ?? null;
    }
    this.scheduleDesktopRecheck();
  }

  /** The "Live desktop" toolbar button, or nothing when unavailable. */
  private renderLiveDesktopButton(session: ObservedSession | null) {
    if (!this.enabledFeatures.liveDesktop || !this.desktopEndpoint) {
      return nothing;
    }
    // An online desktop remains usable between conversation turns.
    if (!session || this.isSessionEnded(session)) return nothing;
    return html`
      <sl-button
        class="live-desktop"
        size="small"
        variant=${this.desktopPanelOpen ? 'primary' : 'default'}
        @click=${() => (this.desktopPanelOpen = !this.desktopPanelOpen)}
      >
        <sl-icon slot="prefix" name="display"></sl-icon>
        Live desktop
      </sl-button>
    `;
  }

  private renderDesktopPanel() {
    const endpoint = this.desktopEndpoint;
    if (!endpoint) return nothing;
    return html`
      <aside class="desktop-panel" aria-label="Live desktop">
        <div class="desktop-panel-header">
          <span
            >Live desktop
            <span class="meta">${endpoint.hostname} ${endpoint.display}</span>
          </span>
          <sl-icon-button
            name="x-lg"
            label="Close live desktop"
            @click=${() => (this.desktopPanelOpen = false)}
          ></sl-icon-button>
        </div>
        <desktop-view
          autoStart
          .endpointId=${endpoint.id}
          .runtimeSessionId=${this.activeSessionId ?? ''}
          ?canControl=${this.canControlDesktop}
        ></desktop-view>
      </aside>
    `;
  }

  private isSessionLive(session: ObservedSession | null): boolean {
    if (!session) return false;
    if (session.status === 'ended' || session.endedAt) return false;
    if (
      agentStateChip((session.raw ?? {}) as Record<string, unknown>).label ===
      'Idle'
    )
      return false;
    return session.status === 'active_now';
  }

  /**
   * Whether the row carried real ledger fields, not just identity.
   *
   * Normalizing a reconstructed search hit fills tokens with zero.
   * The toolbar must not report those as measured tokens.
   */
  private sessionRowHasLedger(session: ObservedSession): boolean {
    const raw = session.raw;
    if (!raw || typeof raw !== 'object') return false;
    const row = raw as Record<string, unknown>;
    if (row.usage_source === 'none') return false;
    return (
      row.token_usage != null ||
      typeof row.estimated_cost === 'number' ||
      typeof row.total_requests === 'number'
    );
  }

  /**
   * Whether the session is over. The rule lives in the shared registry
   * (src/actions/runtime-session-actions.ts) so this toolbar and any list
   * offering End session cannot drift apart.
   */
  private isSessionEnded(session: ObservedSession | null): boolean {
    if (!session) return false;
    return isRuntimeSessionEnded(this.sessionActionResource(session));
  }

  private sessionActionResource(
    session: ObservedSession
  ): RuntimeSessionActionResource {
    return {
      id: session.id,
      status: session.status,
      ended_at: session.endedAt,
      flow_execution_id: session.flowExecutionId,
    };
  }

  /**
   * The session's End session control, or nothing when the session has
   * already ended. Availability comes from the registry, not from a
   * predicate written into the template.
   */
  private endSessionAction(session: ObservedSession | null) {
    if (!session || !session.canLoadEvents) return undefined;
    if (!this.enabledFeatures.endSession) return undefined;
    return runtimeSessionActions(this.sessionActionResource(session), {
      onEnd: () => void this.endActiveSession(),
    }).find((action) => action.id === 'end-session');
  }

  private listHref(): string {
    const url = new URL(window.location.href);
    for (const key of ['sessionId', 'turn', 'artifact', 'replay', 'spawn_id'])
      url.searchParams.delete(key);
    return `${url.pathname}${url.search}`;
  }

  /** Focus the named detail after a list or search navigation. */
  public async focusDetail(): Promise<void> {
    await this.updateComplete;
    const heading =
      this.renderRoot.querySelector<HTMLElement>('#session-title');
    const target =
      heading ?? this.renderRoot.querySelector<HTMLElement>('#session-detail');
    target?.focus({ preventScroll: true });
    if (this.listDetail) {
      this.scrollIntoView({ block: 'start' });
      const content = this.renderRoot.querySelector('.content');
      if (content) content.scrollTop = 0;
    } else target?.scrollIntoView({ block: 'start' });
  }

  @state() private listWidth = 360;

  private resizeList(event: KeyboardEvent): void {
    const next: Record<string, number> = {
      ArrowLeft: this.listWidth - LIST_WIDTH_STEP_PX,
      ArrowRight: this.listWidth + LIST_WIDTH_STEP_PX,
      Home: MIN_LIST_WIDTH_PX,
      End: MAX_LIST_WIDTH_PX,
    };
    if (!Number.isFinite(next[event.key])) return;
    event.preventDefault();
    this.listWidth = clampListWidth(next[event.key]);
  }

  private renderListDivider() {
    return html`<div
      class="list-divider"
      role="separator"
      aria-label="Session list width"
      aria-orientation="vertical"
      aria-valuemin=${MIN_LIST_WIDTH_PX}
      aria-valuemax=${MAX_LIST_WIDTH_PX}
      aria-valuenow=${this.listWidth}
      tabindex="0"
      @keydown=${this.resizeList}
      @pointerdown=${(event: PointerEvent) => {
        if (event.button === 0)
          (event.currentTarget as HTMLElement).setPointerCapture(
            event.pointerId
          );
      }}
      @pointermove=${(event: PointerEvent) => {
        const divider = event.currentTarget as HTMLElement;
        if (!divider.hasPointerCapture(event.pointerId)) return;
        const x =
          event.clientX -
          divider.parentElement!.getBoundingClientRect().left -
          divider.offsetWidth / 2;
        this.listWidth = clampListWidth(x);
      }}
    ></div>`;
  }

  private renderFamily(session: ObservedSession) {
    const parentId = session.parentSessionId;
    const rows = this.observedSessions.filter(
      (row) =>
        row.id !== session.id &&
        row.id !== parentId &&
        (row.parentSessionId === session.id ||
          (parentId && row.parentSessionId === parentId))
    );
    if (!parentId && !rows.length) return nothing;
    const parent = parentId
      ? this.observedSessions.find((row) => row.id === parentId)
      : null;
    const role = session.subagentRole || session.spawnLabel;
    return html`<details data-session-family>
      <summary>
        ${parentId ? html`<span data-session-lineage>Subagent${role ? ` · ${role}` : ''} · Parent: ${parent?.title || parentId.slice(0, 8)}</span> · ` : nothing}
        Related sessions (${rows.length + (parentId ? 1 : 0)})
      </summary>
      <nav aria-label="Related sessions">
        ${
          parentId
            ? html`<div>
                <a
                  data-parent-session
                  href=${consoleHref(`/console/runtime-sessions?sessionId=${encodeURIComponent(parentId)}`)}
                >
                  Parent: ${parent?.title || parentId.slice(0, 8)}</a
                >
              </div>`
            : nothing
        }
        ${rows.map(
          (row) =>
            html`<div>
              <a
                href=${consoleHref(`/console/runtime-sessions?sessionId=${encodeURIComponent(row.id)}`)}
              >
                ${row.parentSessionId === session.id ? 'Subagent' : 'Sibling'}:
                ${row.title || row.id.slice(0, 8)}</a
              >
              ${row.subagentRole ? ` · ${row.subagentRole}` : nothing}
            </div>`
        )}
      </nav>
    </details>`;
  }

  /** Why a session has no summary. The case page says it in its Result. */
  private renderSummariesOff(session: ObservedSession): unknown {
    const setting = this.summarySetting;
    if (
      this.caseMode ||
      !session.raw ||
      (session.raw as { summary?: string | null }).summary ||
      !setting ||
      setting.enabled
    )
      return nothing;
    return html`<p class="summaries-off" data-testid="summaries-off">
      No summary. <a href=${SESSION_SUMMARIES_HREF}>Session summaries</a> are
      ${summariesOffClause(setting.off_since, setting.off_reason)}
    </p>`;
  }

  private renderSessionHeader(): ReturnType<typeof html> | typeof nothing {
    const session = this.activeSession;
    if (!session) return nothing;
    const chip = terminalSessionChip(session);
    // In a case the header already names the session, agent, start and
    // state; keep the id, lineage, ledger and resume details here.
    const identity = this.caseMode
      ? html`<div class="session-identity">
          <span class="session-id"
            ><span title=${session.id}>${session.id.slice(0, 8)}</span>
            <sl-copy-button
              value=${session.id}
              copy-label="Copy session ID"
              success-label="Session ID copied"
            ></sl-copy-button>
          </span>
        </div>`
      : null;
    return html`<header class="session-heading">
      ${this.caseMode ? nothing : html`<h2 id="session-title" tabindex="-1">${session.title}</h2>`}
      ${
        identity ??
        html`<div class="session-identity">
          <span data-session-owner
            >${
              session.flowHref
                ? html`Flow
                    <a href=${session.flowHref}
                      >${session.flowName || 'Open flow'}</a
                    >`
                : session.agentHref
                  ? html`Agent
                      <a href=${session.agentHref}
                        >${session.agentName || 'Open agent'}</a
                      >`
                  : html`Agent
                    ${session.agentName || session.runtimePrincipalName || session.subtitle || 'Unknown'}`
            }</span
          >
          ${session.startedAt ? html`<time datetime=${session.startedAt} title=${formatAbsoluteTime(session.startedAt)}>Started ${formatRelativeTime(session.startedAt)}</time>` : nothing}
          <sl-badge
            class="chip"
            variant=${chip.variant}
            title=${chip.title}
            pill
            >${chip.label}</sl-badge
          >
          <span class="session-id"
            ><span title=${session.id}>${session.id.slice(0, 8)}</span>
            <sl-copy-button
              value=${session.id}
              copy-label="Copy session ID"
              success-label="Session ID copied"
            ></sl-copy-button>
          </span>
        </div>`
      }
      ${this.renderFamily(session)} ${this.renderSummariesOff(session)}
      ${
        this.sessionRowHasLedger(session)
          ? html`<dl class="session-facts">
              <div>
                <dt>Tokens</dt>
                <dd title=${formatCountExact(session.tokenUsage.total_tokens)}>
                  ${formatCount(session.tokenUsage.total_tokens)}
                </dd>
              </div>
              ${
                this.caseMode
                  ? nothing
                  : sessionCostWithheld(session.raw)
                    ? html`<div>
                        <dt>Cost</dt>
                        <dd title="Spend is restricted">Withheld</dd>
                      </div>`
                    : session.estimatedCost !== null
                      ? html`<div>
                          <dt>Cost est.</dt>
                          <dd>${formatCost(session.estimatedCost)}</dd>
                        </div>`
                      : nothing
              }
            </dl>`
          : nothing
      }
      <session-resume-info
        .session=${session.raw ?? null}
      ></session-resume-info>
    </header>`;
  }

  private renderToolbar() {
    const session = this.activeSession;
    const live =
      this.isSessionLive(session) &&
      (!this.caseMode || this.enabledFeatures.liveFollow);
    const endAction = this.endSessionAction(session);

    // With no sessions there is nothing to follow, pause, replay, filter or
    // refresh, so the full toolbar is six controls that all do nothing. Show
    // only that we are listening, and reveal the toolbar when the first
    // session arrives.
    if (this.observedSessions.length === 0) {
      if (this.caseMode) return nothing;
      return html`
        <div class="toolbar toolbar-waiting">
          <span class="live-indicator pulsing" title="Realtime session updates">
            <span class="live-dot"></span>
            Live · waiting for first session
          </span>
        </div>
      `;
    }

    return html`
      <div class="toolbar">
        <div>
          <div class="summary-row">
            ${
              live
                ? html`<span
                    class="live-indicator"
                    title="Realtime session updates"
                  >
                    <span class="live-dot"></span>
                    ${this.follow.following ? 'Following live' : 'Paused'}
                  </span>`
                : nothing
            }
          </div>
        </div>
        <div class="mode-row">
          ${
            session && this.loadedActivityPages[session.id]?.hasNewer
              ? html`<sl-button
                  size="small"
                  data-load-newer-activity
                  ?loading=${this.loadingMoreEventsForSessionId === session.id}
                  @click=${() => void this.loadNewerActivity(session.id)}
                  >Load newer activity</sl-button
                >`
              : nothing
          }
          ${
            this.enabledFeatures.liveFollow && live
              ? html`
                  <sl-button
                    size="small"
                    variant=${this.follow.following ? 'primary' : 'default'}
                    @click=${() => this.follow.toggle()}
                  >
                    ${this.follow.following ? 'Pause follow' : 'Follow live'}
                  </sl-button>
                `
              : nothing
          }
          ${
            this.enabledFeatures.replayModes && !this.caseMode
              ? html`
                  ${this.renderModes(this.replayModeTabs.slice(0, 2), 'Session view')}
                  <details class="analysis-tools">
                    <summary>
                      ${this.replayModeTabs.slice(2).find((tab) => tab.mode === this.replayMode)?.label || 'Analysis'}
                    </summary>
                    ${this.renderModes(this.replayModeTabs.slice(2), 'Analysis')}
                  </details>
                `
              : nothing
          }
          <sl-button
            size="small"
            ?hidden=${!!this.caseMode && this.caseMode !== 'live'}
            aria-pressed=${String(this.requestsView)}
            variant=${this.requestsView ? 'primary' : 'default'}
            @click=${() => {
              if (this.caseMode === 'live') {
                this.dispatchEvent(new CustomEvent('case-live'));
              } else if (this.requestsView) {
                this.requestsView = false;
              } else {
                void this.openRequestsView({
                  failedOnly: this.requestsFailedOnly,
                });
              }
            }}
          >
            <sl-icon slot="prefix" name="list-columns-reverse"></sl-icon>
            ${this.caseMode ? 'Back to Live' : 'Usage log'}
          </sl-button>
          ${this.renderLiveDesktopButton(session)} ${this.renderTalkButton()}
          ${this.renderMoreActions(session)}
          ${
            !this.caseMode && session && this.isLiveRunnerSession(session)
              ? html`<sl-button
                  class="destructive runner-stop"
                  data-testid="runner-session-stop"
                  size="small"
                  variant="danger"
                  outline
                  @click=${() => void this.stopActiveRunnerSession()}
                >
                  ${this.stoppingRunnerSessions.has(session.id) ? 'Kill' : 'Stop'}
                </sl-button>`
              : nothing
          }
          ${
            endAction
              ? html`
                  <!-- DESIGN "Destructive actions": danger outline, last in
                       the row, and gone once there is nothing left to end.
                       Shape and availability both come from the registry. -->
                  <sl-button
                    class="destructive"
                    size="small"
                    variant=${endAction.variant || 'danger'}
                    ?outline=${endAction.outline !== false}
                    @click=${() => endAction.onClick?.()}
                  >
                    ${endAction.label}
                  </sl-button>
                `
              : nothing
          }
        </div>
        ${this.renderOptimizeHint()}
      </div>
    `;
  }

  /**
   * Refresh and the evidence export sit in one overflow menu, so the toolbar
   * stays one row at 1440 and the first turn is above the fold (#1689).
   * The destructive group keeps its own place at the end of the row.
   */
  private renderMoreActions(session: ObservedSession | null) {
    return html`<sl-dropdown class="more-actions" placement="bottom-end" hoist>
      <sl-button
        slot="trigger"
        size="small"
        aria-label="More actions"
        data-testid="session-more-actions"
      >
        <sl-icon name="three-dots" label="More actions"></sl-icon>
      </sl-button>
      <sl-menu>
        <sl-menu-item
          data-testid="session-refresh"
          @click=${() => this.reloadActiveSession()}
        >
          <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
          Refresh
        </sl-menu-item>
        ${this.renderEvidenceExportItem(session)}
      </sl-menu>
    </sl-dropdown>`;
  }

  /**
   * Open the period export pre-filtered to this session (#1088), so its
   * transcripts, screenshots and files leave with a sha256 each.
   */
  private renderEvidenceExportItem(session: ObservedSession | null) {
    // Synthetic observer rows (gateway-only traffic) have no session to export.
    if (!session || !isUuid(session.id)) return nothing;
    const href = sessionExportHref({
      id: session.id,
      started_at: session.startedAt,
      last_activity_at: session.lastActivityAt,
      ended_at: session.endedAt,
    });
    return html`<sl-menu-item
      data-testid="add-to-evidence-export"
      data-href=${href}
      title="Open the signed period export limited to this session's artifacts"
      @click=${() => {
        window.location.href = href;
      }}
    >
      <sl-icon slot="prefix" name="box-arrow-up"></sl-icon>
      Add to evidence export
    </sl-menu-item>`;
  }

  /**
   * Talk about the session the operator is reading, so the window opens on
   * the same conversation rather than on whatever is newest.
   */
  /** Play or pause the recording from the case header. */
  public toggleReplayPlayback(): boolean {
    const panel = this.renderRoot.querySelector('session-replay-panel') as
      (HTMLElement & { togglePlayback?: () => boolean }) | null;
    return panel?.togglePlayback?.() ?? false;
  }

  private renderTalkButton() {
    if (this.caseMode) return nothing;
    if (this.listDetail) {
      const session = this.activeSession;
      if (
        !session?.agentId ||
        this.isSessionEnded(session) ||
        session.id !== this.selectedSessionId ||
        this.controlTarget?.sessionId !== session.id ||
        this.controlTarget.agentId !== session.agentId
      )
        return nothing;
      // The session-bound Talk composer owns takeover and rechecks delivery
      // before sending. Reading or opening a session never takes control.
      return html`<sl-button
        size="small"
        variant="primary"
        data-session-takeover
        href=${talkRoutePath(session.agentId, session.id, { sourceContext: 'runtime-sessions' })}
      >
        Take over
      </sl-button>`;
    }
    if (!this.talkAgent) return nothing;
    const session = this.activeSession;
    return html`<talk-button
      .agent=${this.talkAgent}
      .session=${
        session?.canLoadEvents && session.id ? { id: session.id } : null
      }
      source-context="session-widget"
      compact
    ></talk-button>`;
  }

  render() {
    if (this.loading && !this.observedSessions.length) {
      return html`
        <div class="loading">
          <sl-spinner></sl-spinner>
          <div>Loading sessions…</div>
        </div>
      `;
    }

    // The case draws its own header, breadcrumb and Back.
    const backLink =
      this.listDetail && !this.caseMode
        ? html`<a
            class="back-to-list"
            href=${this.listHref()}
            @click=${(event: MouseEvent) => {
              if (
                event.button !== 0 ||
                event.metaKey ||
                event.ctrlKey ||
                event.shiftKey ||
                event.altKey
              )
                return;
              event.preventDefault();
              this.dispatchEvent(
                new CustomEvent('session-list-back', {
                  bubbles: true,
                  composed: true,
                })
              );
            }}
            >← Back to sessions</a
          >`
        : nothing;

    // A linked reader has its own loading/error state. The live waiting
    // toolbar and empty replay instructions belong to an unselected list.
    if (
      this.listDetail &&
      this.showDetail &&
      (this.pinnedSessionPending || this.pinnedSessionError)
    ) {
      return html`<div class="observer list-detail show-detail">
        <div
          class="content"
          id="session-detail"
          role="region"
          aria-label="Session detail"
          tabindex="-1"
        >
          ${backLink}
          ${
            this.pinnedSessionError
              ? html`<p role="alert">${this.pinnedSessionError}</p>`
              : html`<p role="status">Loading selected session…</p>`
          }
        </div>
      </div>`;
    }

    const content = html`
      <div
        class="content"
        id="session-detail"
        role="region"
        aria-label="Session detail"
        tabindex="-1"
        @wheel=${() => {
          this.recordingLastUserScroll = Date.now();
        }}
        @touchmove=${() => {
          this.recordingLastUserScroll = Date.now();
        }}
        @pointerdown=${() => {
          this.recordingLastUserScroll = Date.now();
        }}
        @pointermove=${(event: PointerEvent) => {
          if (event.buttons) this.recordingLastUserScroll = Date.now();
        }}
        @keydown=${(event: KeyboardEvent) => {
          this.recordingPlayer?.handleShortcut(event);
          if (
            [
              'ArrowUp',
              'ArrowDown',
              'PageUp',
              'PageDown',
              'Home',
              'End',
            ].includes(event.key)
          )
            this.recordingLastUserScroll = Date.now();
        }}
        @recording-seek=${(event: CustomEvent<{ activityId: string }>) => this.seekRecording(event.detail.activityId)}
        @recording-open=${(event: CustomEvent<{ artifactId: string }>) => this.recordingPlayer?.selectRecording(event.detail.artifactId)}
        @browser-step-open=${(event: CustomEvent<{ key: string }>) =>
          this.openBrowserStepViewer(event.detail.key)}
        @artifact-open=${(event: CustomEvent<{ artifactId: string }>) =>
          this.openArtifactViewer(event.detail.artifactId)}
        @artifact-scrub=${(event: CustomEvent<{ artifactId: string }>) =>
          void this.scrollToArtifact(event.detail.artifactId)}
      >
        ${backLink}
        ${
          this.caseMode === 'replay'
            ? html`<div class="case-row">
                ${this.renderSessionHeader()} ${this.renderToolbar()}
              </div>`
            : html`${this.renderSessionHeader()} ${this.renderToolbar()}`
        }
        ${this.pinnedSessionError ? html`<p role="alert">${this.pinnedSessionError}</p>` : nothing}
        ${this.pinnedSessionPending ? html`<p role="status">Loading selected session…</p>` : nothing}
        ${
          this.error
            ? html`
                <sl-alert variant="danger" open>
                  <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                  ${this.error}
                </sl-alert>
              `
            : nothing
        }
        ${
          this.requestsView
            ? html`
                <session-request-timeline
                  .hideCost=${this.hideActiveCost}
                  .requests=${
                    this.activeSessionId
                      ? this.loadedRequests[this.activeSessionId] || []
                      : []
                  }
                  .total=${
                    this.activeSessionId
                      ? (this.loadedRequestPages[this.activeSessionId]?.total ??
                        0)
                      : 0
                  }
                  .failedCount=${
                    this.activeSessionId
                      ? (this.requestFailedCount[this.activeSessionId] ?? 0)
                      : 0
                  }
                  .failedOnly=${this.requestsFailedOnly}
                  .cacheSummary=${
                    this.activeSessionId
                      ? this.requestCacheSummary[this.activeSessionId]
                      : undefined
                  }
                  .subscriptionUsage=${
                    this.activeSessionId
                      ? this.requestSubscriptionUsage[this.activeSessionId]
                      : undefined
                  }
                  .loading=${
                    this.loadingRequestsForSessionId === this.activeSessionId
                  }
                  .hasMore=${
                    this.activeSessionId
                      ? (this.loadedRequestPages[this.activeSessionId]
                          ?.hasMore ?? false)
                      : false
                  }
                  @request-timeline-failed-only=${(event: CustomEvent) =>
                    this.setRequestsFailedOnly(
                      Boolean(event.detail?.failedOnly)
                    )}
                  @request-timeline-load-more=${() =>
                    this.activeSessionId
                      ? this.loadSessionRequests(this.activeSessionId)
                      : undefined}
                ></session-request-timeline>
              `
            : nothing
        }
        ${
          this.budgetDialogSession
            ? html`
                <sl-dialog
                  label="Create budget for this agent"
                  open
                  @sl-after-hide=${() => {
                    this.budgetDialogSession = null;
                  }}
                >
                  <div>
                    Create a hard spend budget for
                    <strong>${this.budgetDialogSession.title}</strong>.
                  </div>
                  <div style="display:flex;gap:8px;margin-top:12px;">
                    <sl-input
                      type="number"
                      label="Hard limit (USD)"
                      .value=${this.budgetDialogLimit}
                      @sl-input=${(event: Event) => {
                        this.budgetDialogLimit = (
                          event.target as HTMLInputElement
                        ).value;
                      }}
                    ></sl-input>
                  </div>
                  ${
                    this.budgetDialogResult
                      ? html`<div style="margin-top:8px;">
                          ${this.budgetDialogResult}
                        </div>`
                      : nothing
                  }
                  <sl-button
                    slot="footer"
                    @click=${() => {
                      this.budgetDialogSession = null;
                    }}
                  >
                    Close
                  </sl-button>
                  <sl-button
                    slot="footer"
                    variant="primary"
                    ?loading=${this.budgetDialogBusy}
                    @click=${() => this.submitBudgetForActiveSession()}
                  >
                    Create budget
                  </sl-button>
                </sl-dialog>
              `
            : nothing
        }
        ${this.renderRecordingPlayer()} ${this.renderConversationView()}
        <!-- Artifacts and the step strip follow the transcript, so the
             first turn starts above the fold at 1440x900 (#1689). -->
        ${this.renderArtifactSummary()} ${this.renderBrowserStepStrip()}
        <session-replay-panel
          @session-live-reload=${() => void this.reloadActiveSession()}
          ?headerTransport=${this.caseMode === 'replay'}
          style=${this.replayMode === 'conversation' ? 'display: none;' : ''}
          .session=${this.activeSession}
          .emptyText=${this.replayEmptyText}
          .events=${this.activeEvents}
          .timelineEvents=${this.activeTimelineEvents}
          .activity=${this.activeActivity}
          .recordingSync=${this.recordingSync}
          .recordingEnabled=${this.recordingEnabled}
          .recordingActivityId=${this.recordingActivityId}
          .syncedRecordingPlayer=${this.enabledFeatures.syncedRecordingPlayer}
          .artifacts=${this.activeArtifacts}
          .artifactKindFilter=${this.artifactKindFilter}
          .highlightArtifactId=${this.highlightedArtifactId}
          .focusEventId=${this.focusTurnId}
          .replayMode=${this.replayMode}
          .loading=${
            this.activeSessionId !== null &&
            this.loadingSessionId === this.activeSessionId
          }
          .rawPayloads=${this.enabledFeatures.rawPayloads}
          .eventDetails=${
            this.hideActiveCost
              ? Object.fromEntries(
                  Object.entries(this.loadedEventDetails).map(([id, event]) => [
                    id,
                    withoutEventCost(event),
                  ])
                )
              : this.loadedEventDetails
          }
          .loadingEventDetails=${this.loadingEventDetails}
          .interactionSummaries=${this.loadedInteractionSummaries}
          .loadingInteractionSummaries=${this.loadingInteractionSummaries}
          .summarizeVisibleContent=${this.summarizeVisibleContent}
          .hasMoreEvents=${(this.activeEventPage?.hasMore ?? false) || (this.activeSessionId ? (this.loadedActivityPages[this.activeSessionId]?.hasMore ?? false) : false)}
          .loadingMoreEvents=${
            this.loadingMoreEventsForSessionId === this.activeSessionId
          }
          .totalEvents=${this.activeEventPage?.total ?? null}
          .optimizationEnabled=${this.enabledFeatures.optimization}
          .sessionTotalTokens=${
            this.activeSession?.tokenUsage?.total_tokens ?? null
          }
          .availableModels=${this.aiModels}
          .availableModelsLoading=${this.aiModelsLoading}
          .optimizationResult=${
            this.activeSessionId
              ? this.loadedOptimizations[this.activeSessionId] || null
              : null
          }
          .optimizationSuggestions=${this.getActiveOptimizationSuggestions()}
          .optimizationAppliedActions=${
            this.activeSessionId
              ? this.loadedOptimizationActions[this.activeSessionId] || []
              : []
          }
          .applyingOptimizationSuggestionId=${
            this.applyingOptimizationSuggestionId
          }
          .loadingOptimization=${
            this.loadingOptimizationForSessionId === this.activeSessionId
          }
          .optimizationJobState=${
            this.activeSessionId
              ? this.optimizationJobStates[this.activeSessionId] || null
              : null
          }
          @session-event-detail-requested=${(event: CustomEvent) =>
            this.loadEventDetail(event.detail.eventId)}
          @session-interaction-summary-requested=${(event: CustomEvent) =>
            this.loadInteractionSummary(event.detail.eventId)}
          @session-events-page-requested=${() =>
            this.activeSessionId
              ? this.loadMoreEvents(this.activeSessionId)
              : undefined}
          @session-replay-metadata-requested=${() =>
            this.activeSessionId
              ? this.loadReplayMetadata(this.activeSessionId)
              : undefined}
          @session-optimization-requested=${(event: CustomEvent) => {
            if (!this.activeSessionId) return;
            // Generation is async now: submit a background job and poll it
            // (the UI shows the analyzing state meanwhile).
            void this.startOptimizationJob(this.activeSessionId, {
              regenerate: Boolean(event.detail?.regenerate),
              modelId: event.detail?.modelId || null,
              eventIds: event.detail?.eventIds || [],
              sourceKinds: event.detail?.sourceKinds || [],
              fromIndex: event.detail?.fromIndex,
              toIndex: event.detail?.toIndex,
            });
            this.loadOptimizationActions(this.activeSessionId);
          }}
          @session-optimization-retry=${() => this.retryOptimizationJob()}
          @session-optimization-apply=${(event: CustomEvent) =>
            this.applyOptimizationSuggestion(event.detail)}
          @session-optimization-actions-requested=${() =>
            this.activeSessionId
              ? this.loadOptimizationActions(this.activeSessionId)
              : undefined}
        ></session-replay-panel>
        ${this.renderRunnerSessionControls()}
        ${
          this.enabledFeatures.similarSessions && this.activeSessionId
            ? html`
                <similar-sessions-panel
                  style="margin-top: var(--sl-spacing-small);"
                  runtime-session-id=${this.activeSessionId}
                  .response=${
                    this.loadedSimilarSessions[this.activeSessionId] || null
                  }
                  .loading=${
                    this.loadingSimilarForSessionId === this.activeSessionId
                  }
                  .error=${this.similarSessionsError}
                  @similar-sessions-requested=${(event: CustomEvent) => {
                    void this.loadSimilarSessions(
                      event.detail.runtimeSessionId
                    );
                  }}
                  @similar-session-selected=${(event: CustomEvent) => {
                    if (
                      this.openSimilarSession(event.detail.runtimeSessionId)
                    ) {
                      event.preventDefault();
                    }
                  }}
                ></similar-sessions-panel>
              `
            : nothing
        }
        ${this.renderBrowserStepViewer()} ${this.renderArtifactViewer()}
      </div>
    `;

    const listCollapsed =
      !this.hideSidebar && this.sidebarCollapsed && Boolean(this.activeSession);
    // While animating, the sidebar DOM stays mounted and only the column
    // width transitions; sidebar-anim-closed is the closed endpoint for both
    // directions (collapsing adds it, expanding starts from it and drops it).
    const animClosed =
      this.sidebarAnimating === 'collapsing' ||
      this.sidebarAnimating === 'expanding';
    const observerClass = this.hideSidebar
      ? 'observer'
      : listCollapsed
        ? 'observer sidebar-collapsed'
        : `observer with-sidebar${animClosed ? ' sidebar-anim-closed' : ''}`;
    return html`
      ${
        this.activeSession && (!this.listDetail || this.showDetail)
          ? html`<a
              class="skip-detail"
              href="#session-detail"
              @click=${(event: Event) => {
                event.preventDefault();
                this.dispatchEvent(
                  new CustomEvent('session-detail-requested', {
                    bubbles: true,
                    composed: true,
                  })
                );
                void this.focusDetail();
              }}
              >Skip to session detail</a
            >`
          : nothing
      }
      <div
        class=${`${observerClass}${this.layout === 'full' ? ' full-layout' : ''}${this.listDetail ? ' list-detail' : ''}${this.showDetail ? ' show-detail' : ''}`}
        style="--list-width: ${this.listWidth}px; ${
          this.layout === 'full'
            ? // A window-high master/detail panel: the list and the session
              // scroll inside it, so a long transcript no longer makes the
              // page 15+ viewports long (#1585). A page with a message box
              // under the panel sets the room that is left above it.
              `height: var(--session-room, max(${FULL_LAYOUT_MIN_HEIGHT_PX}px, calc(100dvh - ${FULL_LAYOUT_CHROME_PX}px)));`
            : 'min-height: 520px;'
        }"
      >
        ${
          this.hideSidebar
            ? nothing
            : listCollapsed
              ? html`
                  <div class="session-picker-bar">
                    <sl-icon-button
                      name="layout-sidebar"
                      label="Show session list"
                      title="Show session list"
                      @click=${() => this.expandSidebar()}
                    ></sl-icon-button>
                    <select
                      class="picker-select"
                      aria-label="Switch session"
                      .value=${this.activeSessionId || ''}
                      @change=${(event: Event) => {
                        const sessionId = (event.target as HTMLSelectElement)
                          .value;
                        if (sessionId)
                          void this.selectSession(sessionId, {
                            userInitiated: true,
                          });
                      }}
                    >
                      ${this.observedSessions.map(
                        (session) => html`
                          <option
                            value=${session.id}
                            ?selected=${session.id === this.activeSessionId}
                          >
                            ${session.title}${
                              session.subtitle ? ` · ${session.subtitle}` : ''
                            }
                          </option>
                        `
                      )}
                    </select>
                    <span class="meta">
                      ${this.observedSessions.length}
                      session${this.observedSessions.length === 1 ? '' : 's'}
                    </span>
                  </div>
                `
              : html`
                  <div class="sidebar">
                    ${
                      this.hideListSearch
                        ? nothing
                        : html`<sl-input
                            aria-label="Search sessions"
                            placeholder="Search sessions"
                            clearable
                            .value=${this.searchQuery}
                            @sl-input=${(event: Event) => {
                              this.searchQuery = (
                                event.target as HTMLInputElement
                              ).value;
                              this.finderSequence++;
                              this.finderController?.abort();
                              this.finderFailed = false;
                              this.foundSessions = null;
                              this.foundSnippets = {};
                              this.foundTurns = {};
                              this.searchNotice = this.searchQuery.trim()
                                ? 'Searching...'
                                : '';
                              clearTimeout(this.finderDebounce);
                              this.finderDebounce = setTimeout(
                                () => void this.findSessions(),
                                250
                              );
                            }}
                            style="margin-bottom: var(--sl-spacing-small);"
                          >
                            <sl-icon name="search" slot="prefix"></sl-icon>
                          </sl-input>`
                    }
                    ${
                      this.searchNotice
                        ? html`<p role="status">
                            ${this.searchNotice}
                            ${!this.foundSessions && this.observedSessions.length ? html`Showing title matches from ${this.observedSessions.length} loaded sessions.` : nothing}
                          </p>`
                        : nothing
                    }
                    ${this.finderFailed ? html`<sl-button size="small" data-testid="retry-find" @click=${() => void this.findSessions()}>Retry</sl-button>` : nothing}
                    ${this.searchQuery.trim() ? html`<sl-button variant="text" size="small" data-search-all @click=${() => Router.go(sessionSearchPath(this.searchQuery.trim()))}>Search all sessions</sl-button>` : nothing}
                    <session-list-panel
                      .snippets=${this.foundSnippets}
                      .matchingTurns=${this.foundTurns}
                      .matchedIds=${this.searchQuery ? (this.foundSessions?.map((row) => row.id) ?? []) : []}
                      .metadataOnly=${this.listDetail}
                      .agentScoped=${this.scope === 'managed_agent'}
                      .sessions=${this.filteredSessions}
                      .activeSessionId=${this.activeSessionId}
                      .emptyText=${
                        this.searchQuery
                          ? this.searchNotice
                            ? 'No matching sessions to display.'
                            : 'No sessions matched. Searched titles, first prompts, directories, agents, IDs and captured content.'
                          : this.observedSessions.length === 0
                            ? this.emptyText
                            : ''
                      }
                      @session-selected=${(event: CustomEvent) => {
                        event.stopPropagation();
                        this.openFromList(
                          event.detail.sessionId,
                          event.detail.artifactKind ?? null,
                          event.detail.turnId
                        );
                      }}
                    ></session-list-panel>
                    <slot name="list-footer"></slot>
                  </div>
                  ${this.listDetail || this.sidebarAnimating ? nothing : this.renderListDivider()}
                `
        }
        ${
          this.desktopPanelOpen &&
          this.desktopEndpoint &&
          this.activeSession &&
          !this.isSessionEnded(this.activeSession)
            ? html`<div class="desktop-split">
                ${content} ${this.renderDesktopPanel()}
              </div>`
            : content
        }
      </div>
    `;
  }
}
