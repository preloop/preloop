import { agentText } from '../utils/agent-text';
import { agentMarkdownCss } from '../utils/markdown';
import { paneClosesActivity } from '../utils/terminal-location';
import type { RecordingSync } from '../types';
import {
  recordingCue,
  recordingEventActivity,
  recordingToolActivity,
} from '../utils/recording-cue';
import {
  approvalStateLabel,
  normalizeApprovalRequest,
} from '../utils/approvals';
import { parseUTCDate } from '../utils/date';
import {
  renderSessionApproval,
  renderSessionActivity,
} from './session-approval-presentation';
import './session-tool-card';
import './session-approval-card';
import './session-live-activity';
import { type SessionApprovalState } from './session-live-activity';
import {
  sessionTools,
  sessionTimelineTime,
  type SessionTool,
} from '../utils/session-live';
import type { ApprovalRequest } from '../types';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { keyed } from 'lit/directives/keyed.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/button-group/button-group.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/range/range.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import {
  TOOL_DETAIL_REQUESTED,
  requestEventDetail,
  requestToolDetails,
  withFullContent,
} from '../utils/event-details';
import type {
  AIModel,
  FlowGatewayConversationPreviewMessage,
  FlowGatewayEvent,
  RuntimeSessionActivityItem,
  RuntimeSessionArtifactDescriptor,
  RuntimeSessionInteractionSummary,
  RuntimeSessionOptimizationAppliedAction,
  RuntimeSessionOptimizationResponse,
  SessionCacheIdleExpiryEvent,
} from '../types';
import type {
  ObservedSession,
  SessionOptimizationSuggestion,
  SessionReplayMode,
} from '../utils/session-observer';
import { visibleLine } from '../utils/visible-text';
import {
  SESSION_EVENTS_PAGE_REQUESTED_EVENT,
  formatCost,
  sessionCost,
  sessionCostWithheld,
  formatNumber,
  getGatewayEventPreviewMessages,
  getGatewayEventUserRequest,
} from '../utils/session-observer';
import { gatewayOutcome, outcomeLabel } from '../utils/outcome-label';
import { getApprovalRepository } from '../utils/approval-identity';
import './repository-chip';
import './browser-step-row';
import './session-artifact-row';
import {
  artifactRowKey,
  artifactRowMetadata,
  artifactView,
  browserStepHasScreenshot,
  browserStepKey,
  isArtifactRow,
  isBrowserStep,
  sortBrowserSteps,
  type ArtifactKindGroup,
} from '../utils/session-artifacts';
import { getExampleSessionOptimization } from '../api';
import { selectArrowStyles } from '../styles/page-frame';
import './preloop-gateway-event';
import './session-optimization-panel';
import {
  countToolRows,
  isSessionContextMessage,
  stripWrapperTags,
} from '../utils/session-turns';
import {
  compareTranscriptActivity,
  hasTruncationMarker,
  matchInjectedSegment,
} from '../utils/transcript';

// The bundled example has no runtime session behind it and nothing can be
// applied from it, so `session` and `applyingSuggestionId` are left at their
// null defaults rather than bound. That is only safe because the panel is
// keyed: Lit reuses DOM across renders, and without a distinct identity a real
// session's values could persist into the example view.
const EXAMPLE_PANEL_KEY = 'session-optimization-example';

type ReplayMessage = FlowGatewayConversationPreviewMessage & {
  key: string;
  event: FlowGatewayEvent | null;
  eventMessageIndex: number | null;
  timestamp: string | null;
  title: string;
};

type ReplayEventMarker = {
  id: string;
  index: number;
  kind: ReplayMarkerKind;
  role: string;
  title: string;
  timestamp: string | null;
  failed: boolean;
};

type ReplayMarkerKind = 'user' | 'agent' | 'system' | 'developer' | 'tool';

type TranscriptFilter = 'all' | 'model' | 'tools' | 'costly';

type TranscriptRow =
  | { kind: 'event'; timestamp: string | null; event: FlowGatewayEvent }
  | {
      kind: 'tool';
      timestamp: string | null;
      item: RuntimeSessionActivityItem;
    };

const TRANSCRIPT_FILTERS: Array<{ id: TranscriptFilter; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'model', label: 'Model calls' },
  { id: 'tools', label: 'Tool calls' },
  { id: 'costly', label: 'Costly first' },
];

// Cap on auto-paging while hunting a deep linked turn. 40 pages of the
// observer's 25-event window is 1,000 turns: enough for a long session,
// not enough to walk an unbounded transcript on a miss.
const FOCUS_JUMP_MAX_PAGES = 40;

// --- Unified sortable chat (turn/delta model) ---------------------------------
//
// Each gateway request is rendered as one "turn". Consecutive agentic requests
// re-send a growing message list, so for each turn we render only the messages
// it ADDED relative to the previous request (the delta) plus that request's
// assistant response. This deduplicates the conversation and makes each turn a
// self-contained, sortable unit.

type ChatSort = 'oldest' | 'newest' | 'costliest' | 'cheapest' | 'type';

type ChatTypeFilter = 'all' | 'messages' | 'tools';

type ChatThresholdMode = 'tokens' | 'cost';

// A single delta message belonging to a turn.
type ChatTurnMessage = FlowGatewayConversationPreviewMessage & {
  key: string;
  signature: string;
  isToolRelated: boolean;
};

// One turn = one gateway request (with only its delta messages) OR a standalone
// supporting-activity message (e.g. an operator/agent-control message) shown
// inline in the chat flow.
type ChatTurnIdleExpiry = {
  idleSeconds: number;
  extraCostUsd: number | null;
  rewrittenTokens: number;
};

type ChatRow = {
  id: string;
  timestamp: string | null;
  turn?: ChatTurn;
  tool?: SessionTool;
  request?: ApprovalRequest;
};

type ChatTurn = {
  id: string;
  index: number;
  event: FlowGatewayEvent | null;
  timestamp: string | null;
  title: string;
  deltaMessages: ChatTurnMessage[];
  totalTokens: number;
  promptTokens: number;
  completionTokens: number;
  // Prompt-cache hits read off the usage details (OpenAI cached_tokens /
  // Anthropic cache_read_input_tokens). null when the payload doesn't carry it.
  cachedTokens: number | null;
  estimatedCost: number | null;
  toolCallCount: number;
  failed: boolean;
  // Activity (operator/talk) turns are NOT gateway requests: they carry no real
  // token/cost/tool stats, so the header suppresses those meaningless zeros.
  isActivity: boolean;
  // Set for a delivered operator note, so a link to the note can land on it.
  noteId?: string | null;
  activityId?: string | null;
  // Set for a `browser_step` activity turn: rendered as a browser-step row
  // with its screenshot thumbnail instead of chat bubbles.
  browserStep?: RuntimeSessionActivityItem | null;
  // Set for an `artifact` activity turn: rendered as a session-artifact-row.
  artifact?: RuntimeSessionActivityItem | null;
  // Measured idle-TTL cache expiry for this turn (from optimize context profile).
  idleExpiry: ChatTurnIdleExpiry | null;
};

const CHAT_SORTS: Array<{ id: ChatSort; label: string }> = [
  { id: 'oldest', label: 'Oldest first' },
  { id: 'newest', label: 'Newest first' },
  { id: 'costliest', label: 'Costliest first' },
  { id: 'cheapest', label: 'Cheapest first' },
  { id: 'type', label: 'By event type' },
];

const CHAT_TYPE_FILTERS: Array<{ id: ChatTypeFilter; label: string }> = [
  { id: 'all', label: 'All' },
  { id: 'messages', label: 'Messages only' },
  { id: 'tools', label: 'Tool calls only' },
];

const REPLAY_MARKER_LEGEND: Array<{ kind: ReplayMarkerKind; label: string }> = [
  { kind: 'user', label: 'User' },
  { kind: 'agent', label: 'Agent' },
  { kind: 'system', label: 'System' },
  { kind: 'developer', label: 'Developer' },
  { kind: 'tool', label: 'Tool call' },
];
const REPLAY_MARKER_KINDS = REPLAY_MARKER_LEGEND.map((item) => item.kind);

// Progressive full-message reveal (#8): show this much initially, then reveal
// another chunk per "Show more" click until the full body is shown.
const MESSAGE_PREVIEW_CHARS = 900;
const MESSAGE_REVEAL_CHUNK_CHARS = 20000;

const REPLAY_MESSAGE_WINDOW_BEFORE = 18;
const REPLAY_MESSAGE_WINDOW_AFTER = 24;
const ESTIMATED_REPLAY_MESSAGE_HEIGHT = 180;
const REPLAY_SCROLL_RESUME_DELAY_MS = 550;

/** The note behind an agent-control timeline row, when it is a delivered note. */
function activityNoteId(item: RuntimeSessionActivityItem): string | null {
  if (item.activity_type !== 'agent_control_message') return null;
  const metadata = (item.metadata || {}) as Record<string, unknown>;
  if (metadata.kind !== 'operator_note') return null;
  const id = metadata.operator_note_id ?? metadata.note_id;
  return typeof id === 'string' && id ? id : null;
}

@customElement('session-replay-panel')
export class SessionReplayPanel extends LitElement {
  @state() private approvalState: SessionApprovalState = {
    requests: [],
    canDecide: false,
    author: '',
    now: Date.now(),
  };
  private renderApproval(request: ApprovalRequest) {
    return renderSessionApproval(this, this.approvalState, request);
  }
  private renderActivity() {
    if (this.replayMode === 'conversation') return nothing;
    // An ended case says so in its header. The strip stays mounted because it
    // also reads the held calls, and shows while one waits.
    const silent =
      this.headerTransport &&
      Boolean(this.session?.endedAt) &&
      !this.approvalState.requests.some((r) => r.status === 'pending');
    return html`<div ?hidden=${silent}>
      ${renderSessionActivity(
        this,
        this.session?.id || '',
        this.events,
        this.activity,
        Boolean(this.session?.endedAt) || paneClosesActivity(this.session),
        this.approvalState,
        (state) => {
          this.approvalState = state;
        }
      )}
    </div>`;
  }
  @property({ attribute: false }) recordingSync: RecordingSync | undefined;
  @property({ type: Boolean }) recordingEnabled = false;
  @property({ attribute: false }) recordingActivityId: string | null = null;
  @property({ type: Boolean }) syncedRecordingPlayer = false;
  /** The session case header owns Play; the bar's button becomes secondary. */
  @property({ type: Boolean }) headerTransport = false;

  @property({ type: Object })
  session: ObservedSession | null = null;

  @property({ type: Array })
  events: FlowGatewayEvent[] = [];

  @property({ type: Array })
  timelineEvents: FlowGatewayEvent[] = [];

  @property({ type: Array })
  activity: RuntimeSessionActivityItem[] = [];

  /** Artifact descriptors by id (sha256, lineage, availability). */
  @property({ attribute: false })
  artifacts: Record<string, RuntimeSessionArtifactDescriptor> = {};

  /** When set, the thread shows only artifact turns of this kind group. */
  @property({ type: String })
  artifactKindFilter: ArtifactKindGroup | null = null;

  /** Artifact turn to highlight (search hit landing, `?artifact=`). */
  @property({ type: String })
  highlightArtifactId: string | null = null;

  @property({ type: String })
  replayMode: SessionReplayMode = 'timeline';

  /**
   * Turn to open at, as either a gateway event id or the api usage id the
   * search corpus names a matching turn by.
   *
   * Set by a deep link (a search snippet, today): the turn is scrolled into
   * view and flashed once, rather than leaving the reader at the top of a
   * session that may be hours long.
   */
  @property({ type: String })
  focusEventId: string | null = null;

  @property({ type: Boolean })
  loading = false;

  /**
   * Copy shown when no session is selected. Parents override this per scope
   * (e.g. the agent-detail observer explains that the first gateway call will
   * appear here) so an empty observer reads as a bounded state, never as a
   * stuck loading screen.
   */
  @property({ type: String })
  emptyText = 'Select a session to follow it live or replay it.';

  @property({ type: Boolean })
  rawPayloads = true;

  @property({ type: Object })
  eventDetails: Record<string, FlowGatewayEvent> = {};

  @property({ type: Object })
  loadingEventDetails: Set<string> = new Set();

  @property({ type: Object })
  interactionSummaries: Record<string, RuntimeSessionInteractionSummary> = {};

  @property({ type: Object })
  loadingInteractionSummaries: Set<string> = new Set();

  @property({ type: Boolean })
  summarizeVisibleContent = false;

  @property({ type: Boolean })
  hasMoreEvents = false;

  @property({ type: Boolean })
  loadingMoreEvents = false;

  @property({ type: Number })
  totalEvents: number | null = null;

  @property({ type: Array })
  optimizationSuggestions: SessionOptimizationSuggestion[] | null = null;

  @property({ type: Boolean })
  optimizationEnabled = false;

  /**
   * The session's token total as the page header shows it. When set, the
   * Requests summary shows this number so one session has one total.
   */
  @property({ type: Number })
  sessionTotalTokens: number | null = null;

  @property({ type: Boolean })
  loadingOptimization = false;

  @property({ type: Array })
  availableModels: AIModel[] = [];

  @property({ type: Boolean })
  availableModelsLoading = false;

  @property({ type: Object })
  optimizationResult: RuntimeSessionOptimizationResponse | null = null;

  /**
   * Async analysis job state from the observer's submit/poll loop. While
   * 'analyzing' or 'failed' the optimize view renders the corresponding
   * approved panel state instead of the controls/results.
   */
  @property({ type: String })
  optimizationJobState: 'analyzing' | 'failed' | null = null;

  @property({ type: Array })
  optimizationAppliedActions: RuntimeSessionOptimizationAppliedAction[] = [];

  @property({ type: String })
  applyingOptimizationSuggestionId: string | null = null;

  /**
   * Bundled example-session result, shown only while the user's own session
   * has produced no suggestions. Kept in separate state from
   * `optimizationResult` so example figures can never be mistaken for — or
   * merged into — the real session's numbers.
   */
  @state()
  private exampleOptimization: RuntimeSessionOptimizationResponse | null = null;

  @state()
  private loadingExampleOptimization = false;

  /** Set once a fetch has been attempted, so a failure is not retried in a loop. */
  private exampleOptimizationRequested = false;

  /** Memoized idle-expiry map keyed by the current optimizationResult reference. */
  private idleExpiryByEventIdCache: {
    source: RuntimeSessionOptimizationResponse | null;
    map: Map<string, ChatTurnIdleExpiry>;
  } | null = null;

  @state()
  private visibleActivityCount = 20;

  @state()
  private expandedMessageKeys = new Set<string>();

  @state()
  private rawEventExpansion = new Map<string, boolean>();

  @state()
  private fullTextEventIds = new Set<string>();

  // Progressive reveal length (in characters) for very large message bodies,
  // keyed by the message's stable `key`. Absent = use the default preview.
  @state()
  private revealedMessageChars = new Map<string, number>();

  // Active transcript filter. 'all' shows everything, 'failed' shows only
  // failed gateway requests (#7), and the object form pins the transcript to a
  // specific set of gateway event ids (#5 inspect contract). A single state
  // drives all three so the filtering mechanism is shared.
  @state()
  private transcriptInspectFilter:
    'all' | 'failed' | { eventIds: Set<string> } = 'all';

  @state()
  private replayActive = false;

  @state()
  private replaySpeedMs = 1200;

  @state()
  private replayIndex = 0;

  @state()
  private replayReversed = false;

  @state()
  private optimizeControlsOpen = false;

  @state()
  private optimizeFromIndex = 0;

  @state()
  private optimizeToIndex = 0;

  @state()
  private optimizeSources = new Set<ReplayMarkerKind>(REPLAY_MARKER_KINDS);

  @state()
  private optimizeModelId: string | null = null;

  @state()
  private visibleReplayKinds = new Set<ReplayMarkerKind>(REPLAY_MARKER_KINDS);

  @state()
  private transcriptFilter: TranscriptFilter = 'all';

  // Unified sortable chat controls. Newest-first is the default: operators
  // open a session to see what it is doing NOW (or what just failed), and the
  // most recent turn answers that without scrolling past the whole history.
  @state()
  private chatSort: ChatSort = 'newest';

  // Requests tab text search and "Copy as text" confirmation.
  @state()
  private chatSearch = '';

  @state()
  private chatCopied = false;

  private chatCopiedTimer?: ReturnType<typeof setTimeout>;

  @state()
  private chatTypeFilter: ChatTypeFilter = 'all';

  @state()
  private chatThreshold = 0;

  @state()
  private chatThresholdMode: ChatThresholdMode = 'tokens';

  // Turns expanded into their full request context (lazy-loaded on expand).
  @state()
  private expandedTurnEventIds = new Set<string>();

  private replayTimer: number | null = null;
  private summaryObserver: IntersectionObserver | null = null;
  private eventPageObserver: IntersectionObserver | null = null;
  private replayDetailObserver: IntersectionObserver | null = null;
  private replayScrollSyncTimer: number | null = null;
  private autoScrollingReplay = false;
  private replayGestureAt = -Infinity;
  private replayPressed = false;
  private suppressNextReplayAutoScroll = false;
  private userScrollingReplay = false;
  private resumeReplayAfterScroll = false;

  static styles = [
    unsafeCSS(agentMarkdownCss),
    css`
      .recording-current {
        outline: 2px solid var(--sl-color-primary-500, #3b82f6);
        outline-offset: 2px;
      }
      .recording-cue {
        font: inherit;
        font-size: 0.75rem;
        cursor: pointer;
      }
      :host {
        display: block;
        min-height: 0;
      }

      .panel {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      /* Deep-link jump status. Meta colour, no filled box: the transcript
       already sits on the surface, and a tinted banner would be a third rung. */
      .focus-jump-hint {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta, 13px);
      }

      .empty,
      .loading {
        align-items: center;
        color: var(--sl-color-neutral-600);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        justify-content: center;
        padding: var(--sl-spacing-x-large);
        text-align: center;
      }

      /* Bundled example session. The banner carries semantic info cyan (this IS
       information about provenance) and sits directly above the figures so the
       "example, not your data" label cannot be missed while reading them. */
      .example-optimization {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }

      .example-banner {
        align-items: flex-start;
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-left: 3px solid var(--sl-color-cyan-500, #30c9e8);
        border-radius: 4px;
        color: var(--sl-color-neutral-700);
        display: flex;
        font-size: var(--sl-font-size-small);
        gap: var(--sl-spacing-small);
        line-height: 1.5;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .example-banner-body {
        flex: 1;
        min-width: 0;
      }

      .example-banner-title {
        color: var(--sl-color-neutral-900);
        font-weight: var(--sl-font-weight-semibold);
      }

      .example-provenance {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        line-height: 1.5;
      }

      .timeline-event,
      .chat-message,
      .chat-turn.browser-step-turn {
        padding: 0;
        border: none;
        background: transparent;
        box-shadow: none;
      }
      .activity-event {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
      }

      .activity-event {
        border-left: 3px solid var(--sl-color-neutral-400);
      }

      .event-header,
      .event-meta-row {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }

      .event-title {
        color: var(--sl-color-neutral-900);
        font-weight: 700;
      }

      .event-meta,
      .preview,
      .segment-title {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .preview {
        color: var(--sl-color-neutral-800);
        margin-top: var(--sl-spacing-small);
        max-height: min(28vh, 220px);
        overflow: auto;
        white-space: pre-wrap;
      }

      .message-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }

      /* Collapsed re-sent context: a quiet secondary strip, not a content card —
       it hides repetition, so it must not compete with the fresh messages. */
      .cached-prefix-details::part(base) {
        background: var(--sl-color-neutral-50);
        border: 1px dashed var(--sl-color-neutral-300);
      }

      .cached-prefix-details::part(header) {
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .chat-message.user {
        border-color: var(--sl-color-primary-200);
        margin-left: clamp(0px, 10%, 72px);
      }

      .chat-message.assistant {
        border-color: var(--sl-color-success-200);
        margin-right: clamp(0px, 10%, 72px);
      }

      .chat-message.failed {
        border-color: var(--sl-color-danger-300);
        box-shadow: inset 3px 0 0 var(--sl-color-danger-500);
      }

      .message-role {
        color: var(--sl-color-neutral-900);
        font-weight: 700;
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .message-text {
        color: var(--sl-color-neutral-800);
        font-size: var(--sl-font-size-small);
        line-height: 1.5;
        max-height: min(40vh, 360px);
        overflow: auto;
        white-space: pre-wrap;
      }
      /* Rendered Markdown spaces its own blocks. */
      .message-text.markdown-body {
        white-space: normal;
      }

      .message-footer {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        margin-top: var(--sl-spacing-x-small);
        text-transform: none;
      }

      .message-metrics {
        align-items: center;
        color: var(--sl-color-neutral-600);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-2x-small);
        margin-top: var(--sl-spacing-x-small);
      }

      .metric-pill {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 999px;
        padding: 1px 7px;
      }

      .metric-pill.danger {
        background: var(--sl-color-danger-50);
        border-color: var(--sl-color-danger-200);
        color: var(--sl-color-danger-700);
      }

      .metric-pill.warning {
        background: var(--sl-color-warning-50);
        border-color: var(--sl-color-warning-200);
        color: var(--sl-color-warning-700);
      }

      .metric-pill.success {
        background: var(--sl-color-success-50);
        border-color: var(--sl-color-success-200);
        color: var(--sl-color-success-700);
      }

      .segment-grid {
        display: grid;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
      }

      .segment {
        background: var(--sl-color-neutral-50);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
      }

      .detail-actions {
        display: flex;
        justify-content: flex-end;
        margin-top: var(--sl-spacing-small);
      }

      .activity-group::part(base) {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        overflow: hidden;
      }

      .activity-group::part(header) {
        background: var(--sl-color-neutral-50);
        color: var(--sl-color-neutral-900);
        font-weight: 700;
      }

      .activity-group-summary {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
        width: 100%;
      }

      .activity-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        max-height: min(55vh, 520px);
        overflow: auto;
        padding-right: var(--sl-spacing-2x-small);
      }

      .supporting-note {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .raw-event-container {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        margin-top: var(--sl-spacing-small);
        max-height: min(65vh, 680px);
        overflow: auto;
      }

      .summary-card {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
      }

      .summary-text {
        color: var(--sl-color-neutral-800);
        line-height: 1.5;
        margin-top: var(--sl-spacing-small);
      }

      .summary-points {
        color: var(--sl-color-neutral-700);
        font-size: var(--sl-font-size-small);
        margin-bottom: 0;
        margin-top: var(--sl-spacing-small);
        padding-left: var(--sl-spacing-large);
      }

      .replay-controls {
        align-items: center;
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
        padding: var(--sl-spacing-small);
      }

      .playback-bar {
        align-items: center;
        display: grid;
        gap: var(--sl-spacing-x-small);
        /* transport group | speed select | reverse | full-width scrubber */
        grid-template-columns: auto auto auto 1fr;
        width: 100%;
      }

      .playback-bar .timeline-wrap {
        grid-column: 4;
      }

      .playback-bar sl-button-group,
      .playback-bar .speed-select-native,
      .playback-bar .reverse-button {
        white-space: nowrap;
      }

      .transport-button sl-icon {
        font-size: 1rem;
      }

      .speed-select-native {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-neutral-800);
        font: inherit;
        height: 30px;
        padding: 0 8px;
        width: 72px;
        ${selectArrowStyles}
      }

      .reverse-button::part(base) {
        min-height: 30px;
        min-width: 30px;
        padding-inline: 0;
      }

      .timeline-wrap {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        min-width: 0;
        position: relative;
        width: 100%;
      }

      .timeline-range {
        accent-color: var(--sl-color-primary-600);
        width: 100%;
      }

      .timeline-markers {
        height: 36px;
        position: relative;
      }

      .timeline-marker {
        background: var(--sl-color-primary-500);
        border: 1px solid var(--sl-color-neutral-0);
        border-radius: 999px;
        cursor: pointer;
        height: 16px;
        padding: 0;
        position: absolute;
        top: 0;
        transform: translateX(-50%);
        width: 4px;
      }

      .timeline-marker.current {
        background: var(--sl-color-warning-500);
        width: 8px;
      }

      .timeline-marker.failed {
        box-shadow: 0 0 0 2px var(--sl-color-danger-500);
      }

      .timeline-datetime-label {
        color: var(--console-meta-color);
        font-size: 0.62rem;
        position: absolute;
        top: 20px;
        transform: translateX(-50%);
        white-space: nowrap;
      }

      .timeline-datetime-label[hidden],
      .optimize-range-label[hidden] {
        display: none;
      }

      /* End labels sit inside the track so they never collide. */
      .timeline-datetime-label.edge-start {
        transform: none;
      }

      .timeline-datetime-label.edge-end {
        transform: translateX(-100%);
      }

      .timeline-marker.user,
      .legend-swatch.user {
        background: var(--sl-color-primary-500);
      }

      .timeline-marker.agent,
      .legend-swatch.agent {
        background: var(--sl-color-success-500);
      }

      .timeline-marker.system,
      .legend-swatch.system {
        background: var(--sl-color-neutral-500);
      }

      .timeline-marker.developer,
      .legend-swatch.developer {
        background: #8b5cf6;
      }

      .timeline-marker.tool,
      .legend-swatch.tool {
        background: var(--sl-color-warning-500);
      }

      .timeline-legend {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
        justify-content: flex-end;
      }

      .legend-item {
        align-items: center;
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 999px;
        color: var(--sl-color-neutral-600);
        display: inline-flex;
        font-size: var(--sl-font-size-x-small);
        gap: 4px;
        line-height: 1.4;
        padding: 2px 8px;
      }

      .legend-item.toggle {
        cursor: pointer;
      }

      .legend-item.off {
        opacity: 0.42;
      }

      .legend-swatch {
        border-radius: 999px;
        display: inline-block;
        height: 8px;
        width: 8px;
      }

      .timeline-label-row {
        align-items: center;
        display: flex;
        justify-content: space-between;
      }

      .replay-stage {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-large);
        padding-bottom: var(--sl-spacing-medium);
      }

      .replay-spacer {
        pointer-events: none;
      }

      .event-page-sentinel {
        height: 1px;
        pointer-events: none;
      }

      .summary-replacement {
        background: var(--sl-color-primary-50);
        border: 1px solid var(--sl-color-primary-200);
        border-radius: var(--sl-border-radius-medium);
        margin-top: var(--sl-spacing-small);
        padding: var(--sl-spacing-small);
      }

      sl-dialog.replay-dialog::part(panel) {
        --width: min(1120px, calc(100vw - 32px));
        max-height: calc(100vh - 32px);
      }

      sl-dialog.replay-dialog::part(body) {
        padding: 0;
      }

      .replay-dialog-body {
        display: grid;
        /* The page sets the width. A long line in a message never does. */
        grid-template-columns: minmax(0, 1fr);
        grid-template-rows: auto minmax(0, 1fr);
        max-height: min(82vh, 860px);
        min-height: min(72vh, 760px);
      }

      .replay-dialog-header {
        background: var(--sl-color-neutral-0);
        border-bottom: 1px solid var(--sl-color-neutral-200);
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-medium);
        position: sticky;
        top: 0;
        z-index: 2;
      }

      .replay-title-row {
        align-items: center;
        display: flex;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }

      .replay-title {
        color: var(--sl-color-neutral-900);
        font-weight: 700;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      .replay-dialog-actions {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: flex-end;
      }

      .replay-control-row {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
      }

      .replay-control-cluster {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }

      .time-select {
        min-width: min(420px, 100%);
      }

      .replay-scrollport {
        background: linear-gradient(
          180deg,
          var(--sl-color-neutral-50),
          var(--sl-color-neutral-0)
        );
        min-height: 0;
        overflow: auto;
        padding: var(--sl-spacing-large);
      }

      .replay-detail-placeholder {
        align-items: center;
        color: var(--sl-color-neutral-600);
        display: flex;
        gap: var(--sl-spacing-small);
        min-height: 76px;
      }

      .transcript-filter-bar {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        justify-content: space-between;
      }

      .chat-control-bar {
        align-items: center;
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        justify-content: space-between;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .chat-control-cluster {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }

      .chat-control-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        font-weight: var(--sl-font-weight-semibold);
      }

      .chat-threshold-input {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-neutral-800);
        font: inherit;
        height: 30px;
        padding: 0 6px;
        width: 96px;
      }

      .chat-threshold-slider {
        --track-color-active: var(--sl-color-primary-500);
        min-width: 120px;
        width: clamp(120px, 18vw, 200px);
      }

      .chat-threshold-slider::part(form-control-label) {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
      }

      .chat-search-input {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-neutral-800);
        font: inherit;
        height: 30px;
        min-width: min(100%, 12rem);
        padding: 0 6px;
      }

      .chat-select {
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-small);
        color: var(--sl-color-neutral-800);
        font: inherit;
        height: 30px;
        padding: 0 8px;
        ${selectArrowStyles}
      }

      /* Whole-session cost picture: a quiet dashboard strip, not a banner. Muted
       secondary metadata in neutral tokens, consistent with the chat styling. */
      .chat-summary-bar {
        align-items: center;
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        color: var(--sl-color-neutral-600);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .chat-summary-item {
        align-items: baseline;
        display: inline-flex;
        gap: var(--sl-spacing-2x-small);
        white-space: nowrap;
      }

      .chat-summary-label {
        color: var(--console-meta-color);
        letter-spacing: 0.02em;
        text-transform: uppercase;
      }

      .chat-summary-value {
        color: var(--sl-color-neutral-800);
        font-weight: var(--sl-font-weight-semibold);
      }

      .chat-summary-value.has-tools {
        color: var(--sl-color-warning-700);
      }

      .chat-summary-value.has-failures {
        color: var(--sl-color-danger-700);
      }

      /* Clickable summary stats: visually identical to the plain spans so the
       bar stays a quiet dashboard, with only cursor + hover underline hinting
       at the jump affordance. */
      .chat-summary-link {
        background: transparent;
        border: none;
        color: inherit;
        cursor: pointer;
        font: inherit;
        padding: 0;
      }

      .chat-summary-link:hover .chat-summary-value {
        text-decoration: underline;
      }

      .chat-summary-sub {
        color: var(--console-meta-color);
      }

      .chat-window-controls {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        margin-block: var(--sl-spacing-medium);
        font-size: var(--sl-font-size-small);
        color: var(--console-meta-color);
      }

      .chat-thread {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      .chat-turn {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-small);
      }

      /* Keyboard navigation target: turns are focusable (j/k navigation), so
       they need a visible focus ring that doesn't fire on mouse clicks. */
      .chat-turn:focus-visible {
        outline: 2px solid var(--sl-color-primary-400);
        outline-offset: 1px;
      }

      /* Transient landing marker for summary-bar jumps. Outline (not
       box-shadow) so it composes with the inset failed/most-expensive
       accents — those are exactly the turns being jumped to. The fade-out is
       animated only for users who have not asked for reduced motion. */
      [data-activity-id],
      [data-recording-activity] {
        scroll-margin-top: 80px;
      }
      .jump-highlight {
        outline: 3px solid var(--sl-color-primary-300);
        outline-offset: 1px;
      }

      @media (prefers-reduced-motion: no-preference) {
        .chat-turn {
          transition: outline-color 0.6s ease;
        }
      }

      .chat-turn.failed {
        border-color: var(--sl-color-danger-300);
        box-shadow: inset 3px 0 0 var(--sl-color-danger-500);
      }

      /* Most-expensive request turn: a subtle warning-toned left accent so the
       cost story is visible without sorting. Failed turns keep their danger
       accent (the .failed rule wins by source order if both apply). */
      .chat-turn.most-expensive {
        border-color: var(--sl-color-warning-300);
        box-shadow: inset 3px 0 0 var(--sl-color-warning-500);
      }

      .chat-turn-cost-chip {
        align-items: center;
        background: var(--sl-color-warning-50);
        border: 1px solid var(--sl-color-warning-200);
        border-radius: 999px;
        color: var(--sl-color-warning-700);
        display: inline-flex;
        font-size: var(--sl-font-size-x-small);
        font-weight: var(--sl-font-weight-semibold);
        gap: var(--sl-spacing-2x-small);
        padding: 1px 8px;
        white-space: nowrap;
      }

      .chat-turn-idle-expiry {
        align-items: center;
        background: var(--sl-color-warning-50);
        border: 1px solid var(--sl-color-warning-200);
        border-radius: var(--sl-border-radius-medium);
        color: var(--sl-color-warning-800);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-2x-small);
        line-height: 1.4;
        margin-top: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
      }

      .chat-turn-header {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        justify-content: space-between;
      }

      .chat-turn-header-main {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }

      .chat-turn-title {
        color: var(--sl-color-neutral-900);
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
      }

      .chat-turn-time {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-weight: var(--sl-font-weight-normal);
      }

      .chat-turn-badges {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }

      /* Per-turn token/cost/tool counts are secondary metadata: quiet, muted,
       lighter weight and a touch smaller than the conversation text. */
      .chat-turn-stat {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-weight: var(--sl-font-weight-normal);
        letter-spacing: 0.01em;
        white-space: nowrap;
      }

      .chat-turn-stat.has-tools {
        color: var(--sl-color-warning-700);
      }

      .chat-turn-bubbles {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
      }

      .chat-turn-empty {
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-x-small);
        font-style: italic;
      }

      .chat-turn-detail {
        border-top: 1px dashed var(--sl-color-neutral-200);
        display: grid;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-x-small);
        padding-top: var(--sl-spacing-small);
      }

      .tool-row {
        align-items: center;
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-left: 3px solid var(--sl-color-amber-400);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        justify-content: space-between;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .tool-row-main {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }

      .tool-row-name {
        font-weight: var(--sl-font-weight-semibold);
        font-size: var(--sl-font-size-small);
      }

      .tool-row-chips {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
      }

      .optimize-drawer {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        display: grid;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-small);
        padding: var(--sl-spacing-small);
      }

      .optimize-controls {
        background: var(--sl-color-neutral-50);
        border-radius: var(--sl-border-radius-medium);
        display: grid;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-small);
      }

      .optimize-control-row {
        align-items: end;
        display: grid;
        gap: var(--sl-spacing-small);
        grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      }

      .optimization-model-select {
        max-width: 320px;
        min-width: 220px;
        width: 100%;
      }

      .optimize-range {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }

      /* Two range inputs overlaid on one shared track so the scope reads as a
       single bar with two thumbs instead of two stacked sliders. */
      .optimize-range-dual {
        position: relative;
        height: 24px;
      }

      .optimize-range-dual::before {
        content: '';
        position: absolute;
        top: 50%;
        left: 0;
        right: 0;
        height: 4px;
        transform: translateY(-50%);
        background: var(--sl-color-neutral-200);
        border-radius: 999px;
      }

      .optimize-range-fill {
        position: absolute;
        top: 50%;
        height: 4px;
        transform: translateY(-50%);
        background: var(--sl-color-primary-500);
        border-radius: 999px;
        pointer-events: none;
      }

      .optimize-range-dual input[type='range'] {
        position: absolute;
        top: 0;
        left: 0;
        width: 100%;
        height: 24px;
        margin: 0;
        -webkit-appearance: none;
        appearance: none;
        background: transparent;
        pointer-events: none;
      }

      .optimize-range-dual input[type='range']::-webkit-slider-thumb {
        -webkit-appearance: none;
        appearance: none;
        pointer-events: auto;
        height: 16px;
        width: 16px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        border: 2px solid var(--sl-color-neutral-0);
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3);
        cursor: pointer;
      }

      .optimize-range-dual input[type='range']::-moz-range-thumb {
        pointer-events: auto;
        height: 16px;
        width: 16px;
        border-radius: 50%;
        background: var(--sl-color-primary-600);
        border: 2px solid var(--sl-color-neutral-0);
        box-shadow: 0 1px 3px rgba(0, 0, 0, 0.3);
        cursor: pointer;
      }

      .optimize-range-dual input[type='range']::-moz-range-track {
        background: transparent;
      }

      .optimize-range-markers {
        height: 30px;
        position: relative;
      }

      .optimize-range-marker {
        background: var(--sl-color-primary-500);
        border: 1px solid var(--sl-color-neutral-0);
        border-radius: 999px;
        height: 12px;
        padding: 0;
        position: absolute;
        top: 0;
        transform: translateX(-50%);
        width: 4px;
      }

      .optimize-range-label {
        color: var(--console-meta-color);
        font-size: 0.58rem;
        position: absolute;
        top: 16px;
        transform: translateX(-50%);
        white-space: nowrap;
      }

      .optimize-range-marker.user {
        background: var(--sl-color-primary-500);
      }

      .optimize-range-marker.agent {
        background: var(--sl-color-success-500);
      }

      .optimize-range-marker.system {
        background: var(--sl-color-neutral-500);
      }

      .optimize-range-marker.developer {
        background: #8b5cf6;
      }

      .optimize-range-marker.tool {
        background: var(--sl-color-warning-500);
      }

      .optimize-range-marker.failed {
        box-shadow: 0 0 0 2px var(--sl-color-danger-500);
      }

      .source-toggle-row {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
      }

      .replay-transcript {
        display: grid;
        grid-template-columns: minmax(0, 1fr);
        gap: var(--sl-spacing-large);
        margin: 0 auto;
        max-width: 920px;
      }

      .transcript-header {
        align-items: center;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }

      .transcript-header .clear-filter-button::part(base) {
        padding-inline: var(--sl-spacing-x-small);
      }

      .replay-message {
        min-width: 0;
        opacity: 0.62;
        overflow-wrap: anywhere;
        scroll-margin: var(--sl-spacing-2x-large);
        transition:
          opacity 120ms ease,
          transform 120ms ease;
      }

      .replay-message.played {
        opacity: 1;
      }

      .replay-message.current .chat-message,
      .replay-message.current .summary-card {
        box-shadow: 0 0 0 3px var(--sl-color-primary-100);
        transform: translateY(-1px);
      }

      .character-row {
        align-items: center;
        display: flex;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-x-small);
      }

      .character-avatar {
        align-items: center;
        background: var(--sl-color-neutral-100);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 999px;
        display: inline-flex;
        font-size: 0.72rem;
        font-weight: 800;
        height: 28px;
        justify-content: center;
        text-transform: uppercase;
        width: 28px;
      }

      @media (max-width: 560px) {
        .playback-bar {
          display: flex;
          flex-wrap: wrap;
        }

        .playback-bar .timeline-wrap {
          flex: 1 1 100%;
        }

        .replay-dialog-header,
        .replay-scrollport {
          padding: var(--sl-spacing-x-small);
        }
      }
    `,
  ];

  // #5 inspect contract: the child optimization panel dispatches
  // 'optimization-inspect-events' (bubbles + composed). Pin the transcript to
  // the referenced gateway events (or the failed-only filter when
  // mode === 'failed'), switch to the replay view, and scroll to the match.
  private readonly handleOptimizationInspectEvents = (event: Event): void => {
    const detail = (event as CustomEvent).detail || {};
    const mode = typeof detail.mode === 'string' ? detail.mode : '';
    const eventIds: string[] = Array.isArray(detail.eventIds)
      ? detail.eventIds.filter((id: unknown): id is string => Boolean(id))
      : [];

    // Make the transcript visible. replayMode is a property the parent owns,
    // but it is reactive: assigning it here switches this component's view
    // immediately so the inspect target is shown without a round-trip.
    if (this.replayMode !== 'replay') {
      this.replayMode = 'replay';
      this.requestReplayMetadata();
    }
    // Inspecting must not be hidden by the per-kind source toggles.
    this.visibleReplayKinds = new Set(REPLAY_MARKER_KINDS);

    if (mode === 'failed' || !eventIds.length) {
      this.transcriptInspectFilter = 'failed';
    } else {
      this.transcriptInspectFilter = { eventIds: new Set(eventIds) };
    }
    this.onTranscriptFilterChanged();
  };

  connectedCallback(): void {
    super.connectedCallback();
    this.timelineObserver?.observe(this);
    this.addEventListener(
      'optimization-inspect-events',
      this.handleOptimizationInspectEvents
    );
  }

  /** The bar can change width without a render, such as a turned phone. */
  private readonly timelineObserver =
    typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => this.fitTimelineLabels());

  /**
   * Keep only the times that have room. The first and last always stay; a
   * phone shows just those, and elsewhere a middle time that would touch a
   * neighbour is left out. Every time is still on its marker.
   */
  private fitTimelineLabels(): void {
    for (const bar of this.renderRoot.querySelectorAll<HTMLElement>(
      '.timeline-markers, .optimize-range-markers'
    )) {
      const labels = [
        ...bar.querySelectorAll<HTMLElement>(
          '.timeline-datetime-label, .optimize-range-label'
        ),
      ];
      if (labels.length < 3 || !bar.clientWidth) continue;
      const phone = window.matchMedia('(max-width: 767px)').matches;
      const middle = labels.slice(1, -1);
      for (const label of middle) label.hidden = phone;
      if (phone) continue;
      const gap = 12;
      const end = labels[labels.length - 1].getBoundingClientRect().left - gap;
      let from = labels[0].getBoundingClientRect().right + gap;
      for (const label of middle) {
        const box = label.getBoundingClientRect();
        if (box.left < from || box.right > end) label.hidden = true;
        else from = box.right + gap;
      }
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.timelineObserver?.disconnect();
    clearTimeout(this.chatCopiedTimer);
    this.removeEventListener(
      'optimization-inspect-events',
      this.handleOptimizationInspectEvents
    );
    this.stopReplay();
    this.summaryObserver?.disconnect();
    this.eventPageObserver?.disconnect();
    this.replayDetailObserver?.disconnect();
    if (this.replayScrollSyncTimer !== null) {
      window.clearTimeout(this.replayScrollSyncTimer);
    }
    if (this.jumpHighlightTimer !== null) {
      window.clearTimeout(this.jumpHighlightTimer);
      this.jumpHighlightTimer = null;
    }
  }

  private get hideCost(): boolean {
    return sessionCostWithheld(this.session?.raw);
  }

  willUpdate(changed: Map<string | number | symbol, unknown>): void {
    if (this.hideCost) {
      if (this.transcriptFilter === 'costly') this.transcriptFilter = 'all';
      if (this.chatSort === 'costliest' || this.chatSort === 'cheapest')
        this.chatSort = 'oldest';
      if (this.chatThresholdMode === 'cost') {
        this.chatThresholdMode = 'tokens';
        this.chatThreshold = 0;
      }
    }
    this.chatFocusToKeep = null;
    if (
      [
        'chatSearch',
        'chatSort',
        'chatTypeFilter',
        'chatThreshold',
        'chatThresholdMode',
        'artifactKindFilter',
      ].some((key) => changed.has(key)) ||
      (changed.has('session') &&
        (changed.get('session') as ObservedSession | null)?.id !==
          this.session?.id)
    ) {
      this.chatWindowStart = 0;
      this.chatWindowAnchor = null;
      this.chatLatestFocusId = null;
    } else if (!changed.has('chatWindowStart')) {
      const first =
        this.renderRoot.querySelector<HTMLElement>('[data-chat-row-id]');
      const focused =
        this.shadowRoot?.activeElement?.closest('[data-chat-row-id]');
      // First may focus its row. Keep following across multiple arrivals while
      // that same focused row stays visible; focus farther down pauses reading.
      const focusedId = focused?.getAttribute('data-chat-row-id');
      if (
        first === focused &&
        first &&
        first.getBoundingClientRect().top >= 0
      ) {
        this.chatLatestFocusId = focusedId ?? null;
      }
      const followingFocus =
        focusedId === this.chatLatestFocusId &&
        focused &&
        focused.getBoundingClientRect().top >= 0;
      if (first?.dataset.chatRowId && focusedId) {
        this.chatFocusToKeep = {
          id: focusedId,
          anchor: first.dataset.chatRowId,
        };
      }
      if (
        first &&
        !followingFocus &&
        (first.getBoundingClientRect().top < 0 || focused)
      ) {
        this.chatWindowAnchor = first.dataset.chatRowId ?? null;
      }
    }
    const previous = changed.get('session') as
      ObservedSession | null | undefined;
    if (changed.has('session') && previous?.id !== this.session?.id)
      this.approvalState = {
        requests: [],
        canDecide: false,
        author: '',
        now: Date.now(),
      };
  }
  private announcedReplayable?: boolean;
  /** The case header offers Play only for something that can play. */
  private announceReplayable(): void {
    if (!this.headerTransport || this.loading || !this.session) return;
    const replayable =
      this.transcriptFilterActive || this.getVisibleReplayMessages().length > 0;
    if (replayable === this.announcedReplayable) return;
    this.announcedReplayable = replayable;
    this.dispatchEvent(
      new CustomEvent('replay-available', {
        detail: { replayable },
        bubbles: true,
        composed: true,
      })
    );
  }

  updated(changed: Map<string | number | symbol, unknown>): void {
    this.announceReplayable();
    this.fitTimelineLabels();
    if (changed.has('availableModels') && !this.optimizeModelId) {
      // Preselect the account default so the optimization model dropdown shows
      // a concrete selection instead of an empty/first-option state.
      const defaultModel = this.getDefaultOptimizationModel();
      if (defaultModel) {
        this.optimizeModelId = defaultModel.id;
      }
    }
    if (
      changed.has('summarizeVisibleContent') ||
      changed.has('chatWindowStart') ||
      changed.has('events') ||
      changed.has('timelineEvents') ||
      changed.has('interactionSummaries')
    ) {
      this.updateSummaryObserver();
    }
    if (
      changed.has('events') ||
      changed.has('hasMoreEvents') ||
      changed.has('loadingMoreEvents') ||
      changed.has('chatWindowStart') ||
      changed.has('chatSearch') ||
      changed.has('chatTypeFilter') ||
      changed.has('chatThreshold') ||
      changed.has('chatThresholdMode') ||
      changed.has('chatSort') ||
      changed.has('artifactKindFilter') ||
      changed.has('activity') ||
      changed.has('eventDetails') ||
      changed.has('approvalState') ||
      changed.has('replayMode')
    ) {
      this.updateEventPageObserver();
    }
    if (changed.has('replayIndex') || changed.has('replayMode')) {
      this.scrollReplayToCurrentMessage();
    }
    if (
      changed.has('replayMode') ||
      changed.has('timelineEvents') ||
      changed.has('events') ||
      changed.has('eventDetails') ||
      changed.has('loadingEventDetails')
    ) {
      this.updateReplayDetailObserver();
    }
    if (changed.has('replayMode')) {
      this.handleReplayModeChange();
    }
    if (
      changed.has('focusEventId') ||
      changed.has('events') ||
      changed.has('activity') ||
      changed.has('hasMoreEvents') ||
      changed.has('loadingMoreEvents')
    ) {
      this.jumpToFocusedTurn();
    }
    if (changed.has('timelineEvents') && this.replayViewActive) {
      const messages = this.getVisibleReplayMessages();
      if (messages.length) {
        this.replayIndex = this.getInitialReplayIndex(messages);
        this.ensureOptimizationBounds(messages);
        this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
      }
    }
  }

  private formatTime(value: string | null | undefined): string {
    if (!value) return 'Unknown time';
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) return value;
    return parsed.toLocaleTimeString();
  }

  // Relative "5m ago" labels for chat turn headers: the elapsed time is what
  // matters when scanning a session, and the precise timestamp stays one hover
  // away (title attribute). The component does not re-render on a timer, so
  // the label reflects render time — acceptable for a replay/history view.
  private formatRelativeTime(value: string | null | undefined): string {
    if (!value) return 'Unknown time';
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) return value;
    const elapsedMs = Date.now() - parsed.getTime();
    if (elapsedMs < 60_000) return 'just now';
    const minutes = Math.floor(elapsedMs / 60_000);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    if (days < 7) return `${days}d ago`;
    // Beyond a week, "42d ago" is harder to place than a plain clock time.
    return this.formatTime(value);
  }

  private formatDateTime(value: string | null | undefined): string {
    if (!value) return 'Unknown time';
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) return value;
    return parsed.toLocaleString();
  }

  private formatTimelineLabel(value: string | null | undefined): string {
    if (!value) return '';
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) return value;
    return `${parsed.toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
    })} ${parsed.toLocaleTimeString(undefined, {
      hour: '2-digit',
      minute: '2-digit',
    })}`;
  }

  private getOutcomeVariant(event: FlowGatewayEvent) {
    const outcome = event.payload?.outcome;
    if (outcome === 'error') return 'danger';
    if (outcome === 'budget_denied') return 'warning';
    if (outcome === 'success') return 'success';
    if (outcome === 'pending') return 'primary';
    return 'neutral';
  }

  private getEventTitle(event: FlowGatewayEvent): string {
    if (event.type.includes('model_gateway')) {
      return (
        event.payload?.model_alias ||
        event.payload?.requested_model ||
        'Model request'
      );
    }
    if (event.payload?.tool_name) {
      return `Tool: ${visibleLine(String(event.payload.tool_name))}`;
    }
    return event.type.replace(/_/g, ' ');
  }

  constructor() {
    super();
    this.addEventListener(
      TOOL_DETAIL_REQUESTED,
      requestToolDetails(this, () => this.toolEvents)
    );
  }

  /** Events whose tool texts are whole once their detail was read. */
  private get toolEvents(): FlowGatewayEvent[] {
    return withFullContent(this.events, this.eventDetails);
  }

  private requestEventDetail(event: FlowGatewayEvent): void {
    requestEventDetail(this, event.id);
  }

  private requestMoreEvents(): void {
    if (!this.hasMoreEvents || this.loadingMoreEvents) return;
    this.dispatchEvent(
      new CustomEvent(SESSION_EVENTS_PAGE_REQUESTED_EVENT, {
        bubbles: true,
        composed: true,
      })
    );
  }

  private requestReplayMetadata(): void {
    this.dispatchEvent(
      new CustomEvent('session-replay-metadata-requested', {
        bubbles: true,
        composed: true,
      })
    );
  }

  private requestInteractionSummary(event: FlowGatewayEvent): void {
    this.dispatchEvent(
      new CustomEvent('session-interaction-summary-requested', {
        detail: { eventId: event.id },
        bubbles: true,
        composed: true,
      })
    );
  }

  private messageContentToText(value: unknown): string {
    if (typeof value === 'string') return value;
    if (Array.isArray(value)) {
      return value
        .map((part) => {
          if (typeof part === 'string') return part;
          if (part && typeof part === 'object') {
            const record = part as Record<string, unknown>;
            return String(record.text || record.content || '');
          }
          return '';
        })
        .filter(Boolean)
        .join('\n');
    }
    return value ? String(value) : '';
  }

  private getRequestMessages(event: FlowGatewayEvent) {
    const request = event.payload?.request;
    const rawMessages =
      request && typeof request === 'object'
        ? (request as { messages?: unknown }).messages
        : null;
    if (!Array.isArray(rawMessages)) return [];
    return rawMessages
      .map((message, index) => {
        if (!message || typeof message !== 'object') return null;
        const record = message as Record<string, unknown>;
        const text = this.messageContentToText(record.content).trim();
        if (!text) return null;
        return {
          role: String(record.role || 'message'),
          text,
          key: `${event.id}:request:${index}`,
        };
      })
      .filter(Boolean) as Array<{ role: string; text: string; key: string }>;
  }

  private toggleMessage(key: string): void {
    const next = new Set(this.expandedMessageKeys);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    this.expandedMessageKeys = next;
  }

  private toggleEventFullText(eventId: string): void {
    const next = new Set(this.fullTextEventIds);
    if (next.has(eventId)) next.delete(eventId);
    else next.add(eventId);
    this.fullTextEventIds = next;
  }

  private showFullReplayMessage(message: ReplayMessage): void {
    const next = new Set(this.fullTextEventIds);
    next.add(message.key);
    this.fullTextEventIds = next;
    // Seed the progressive reveal at the first chunk so very large bodies are
    // read incrementally rather than dumped all at once (#8).
    const reveals = new Map(this.revealedMessageChars);
    reveals.set(message.key, MESSAGE_REVEAL_CHUNK_CHARS);
    this.revealedMessageChars = reveals;
    if (message.event && !this.eventDetails[message.event.id]) {
      this.requestEventDetail(message.event);
    }
  }

  // Reveal the next chunk of a large message, clamped to its full length (#8).
  private revealMoreMessage(message: ReplayMessage, fullLength: number): void {
    const current =
      this.revealedMessageChars.get(message.key) ?? MESSAGE_REVEAL_CHUNK_CHARS;
    const reveals = new Map(this.revealedMessageChars);
    reveals.set(
      message.key,
      Math.min(current + MESSAGE_REVEAL_CHUNK_CHARS, fullLength)
    );
    this.revealedMessageChars = reveals;
  }

  // Collapse a fully/partially revealed message back to the preview and reset
  // its reveal progress so re-expanding starts from the first chunk.
  private collapseFullReplayMessage(message: ReplayMessage): void {
    const next = new Set(this.fullTextEventIds);
    next.delete(message.key);
    this.fullTextEventIds = next;
    if (this.revealedMessageChars.has(message.key)) {
      const reveals = new Map(this.revealedMessageChars);
      reveals.delete(message.key);
      this.revealedMessageChars = reveals;
    }
  }

  private eventNeedsSummary(event: FlowGatewayEvent): boolean {
    const userRequest = getGatewayEventUserRequest(event) || '';
    const messages = getGatewayEventPreviewMessages(event);
    return (
      userRequest.length > 420 ||
      messages.some((message) => (message.text || '').length > 420) ||
      Number(event.payload?.total_tokens || 0) > 4000
    );
  }

  private updateSummaryObserver(): void {
    this.summaryObserver?.disconnect();
    this.summaryObserver = null;
    if (!this.summarizeVisibleContent) return;

    this.summaryObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const eventId = (entry.target as HTMLElement).dataset.eventId;
          const event = this.events.find(
            (candidate) => candidate.id === eventId
          );
          if (!event || !this.eventNeedsSummary(event)) continue;
          if (this.interactionSummaries[event.id]) continue;
          if (this.loadingInteractionSummaries.has(event.id)) continue;
          this.requestInteractionSummary(event);
        }
      },
      {
        root: null,
        rootMargin: '240px 0px',
        threshold: 0.01,
      }
    );

    this.updateComplete.then(() => {
      this.renderRoot
        .querySelectorAll<HTMLElement>('.summary-candidate[data-event-id]')
        .forEach((element) => this.summaryObserver?.observe(element));
    });
  }

  private updateEventPageObserver(): void {
    this.eventPageObserver?.disconnect();
    this.eventPageObserver = null;
    if (!this.hasMoreEvents || this.loadingMoreEvents) return;

    this.eventPageObserver = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          this.requestMoreEvents();
        }
      },
      {
        root: null,
        rootMargin: '640px 0px',
        threshold: 0.01,
      }
    );

    this.updateComplete.then(() => {
      this.renderRoot
        .querySelectorAll<HTMLElement>('.event-page-sentinel')
        .forEach((element) => this.eventPageObserver?.observe(element));
    });
  }

  private get replayViewActive(): boolean {
    return this.replayMode === 'replay';
  }

  private handleReplayModeChange(): void {
    if (this.replayViewActive) {
      this.initializeReplayView();
      return;
    }
    this.pauseReplay();
    // Do NOT auto-generate optimization suggestions on entering the optimize
    // view. We only render previously cached results here; (re)generation
    // happens exclusively when the user clicks the explicit Generate /
    // Regenerate button.
  }

  private updateReplayDetailObserver(): void {
    this.replayDetailObserver?.disconnect();
    this.replayDetailObserver = null;
    if (!this.replayViewActive) return;

    this.replayDetailObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const eventId = (entry.target as HTMLElement).dataset.eventId;
          const event = this.getReplayEventById(eventId);
          if (!event || this.eventDetails[event.id]) continue;
          if (this.loadingEventDetails.has(event.id)) continue;
          this.requestEventDetail(event);
        }
      },
      {
        root: this.renderRoot.querySelector('.replay-scrollport'),
        rootMargin: '360px 0px',
        threshold: 0.01,
      }
    );

    this.updateComplete.then(() => {
      this.renderRoot
        .querySelectorAll<HTMLElement>(
          '.replay-detail-placeholder[data-event-id]'
        )
        .forEach((element) => this.replayDetailObserver?.observe(element));
    });
  }

  private getReplayEventById(
    eventId: string | undefined
  ): FlowGatewayEvent | null {
    if (!eventId) return null;
    return (
      this.eventDetails[eventId] ||
      this.events.find((event) => event.id === eventId) ||
      this.timelineEvents.find((event) => event.id === eventId) ||
      null
    );
  }

  private getReplayMessages(): ReplayMessage[] {
    const detailedEventIds = new Set([
      ...this.events.map((event) => event.id),
      ...Object.keys(this.eventDetails),
    ]);
    const replayEvents = this.mergeReplayEvents(
      this.timelineEvents.length ? this.timelineEvents : this.events,
      this.events,
      Object.values(this.eventDetails)
    );
    const eventMessages = replayEvents.flatMap((event): ReplayMessage[] => {
      const previewMessages = getGatewayEventPreviewMessages(event);
      if (previewMessages.length) {
        return previewMessages.map((message, index) => ({
          ...message,
          key: `${event.id}:replay:${index}`,
          event,
          eventMessageIndex: message.position ?? index,
          timestamp: event.timestamp,
          title: this.getEventTitle(event),
        }));
      }
      return [
        {
          role: 'message',
          source: 'metadata',
          text: detailedEventIds.has(event.id)
            ? 'No conversation preview captured for this event.'
            : null,
          truncated: !detailedEventIds.has(event.id),
          key: `${event.id}:replay:metadata`,
          event,
          eventMessageIndex: null,
          timestamp: event.timestamp,
          title: this.getEventTitle(event),
        },
      ];
    });
    const activityMessages: ReplayMessage[] =
      this.getAgentControlActivityMessages().map((message, index) => ({
        ...message,
        key: `activity:replay:${index}`,
        event: null,
        eventMessageIndex: null,
        timestamp: message.timestamp || null,
        title: this.getActivityTurnLabel(message),
      }));
    const messages: ReplayMessage[] = [
      ...eventMessages,
      ...activityMessages,
    ].sort(
      (left, right) =>
        parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime() -
        parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime()
    );
    return this.replayReversed ? messages.reverse() : messages;
  }

  private getVisibleReplayMessages(): ReplayMessage[] {
    return this.getReplayMessages().filter((message) => {
      if (!this.messageMatchesTranscriptFilter(message)) return false;
      if (!message.event) return this.visibleReplayKinds.has('developer');
      const kind = this.getReplayMarkerKind(
        message.event,
        message.role || message.source || 'message'
      );
      return this.visibleReplayKinds.has(kind);
    });
  }

  // The underlying gateway event id a replay message belongs to (null for
  // standalone activity/developer messages that aren't gateway requests).
  private getMessageEventId(message: ReplayMessage): string | null {
    return message.event?.id ?? null;
  }

  // #5/#7 transcript filter predicate. Shared by the failed-only toggle and the
  // inspect-by-event-ids contract so a single @state drives both.
  private messageMatchesTranscriptFilter(message: ReplayMessage): boolean {
    const filter = this.transcriptInspectFilter;
    if (filter === 'all') return true;
    if (filter === 'failed') return this.eventIsFailure(message.event);
    const eventId = this.getMessageEventId(message);
    return eventId !== null && filter.eventIds.has(eventId);
  }

  private get transcriptFilterActive(): boolean {
    return this.transcriptInspectFilter !== 'all';
  }

  private describeTranscriptFilter(): string {
    const filter = this.transcriptInspectFilter;
    if (filter === 'failed') return 'Failed requests only';
    if (filter !== 'all') {
      const count = filter.eventIds.size;
      return `Inspecting ${count} request${count === 1 ? '' : 's'}`;
    }
    return '';
  }

  // Toggle the #7 "Failed only" filter. Clears any inspect-by-id pin.
  private toggleFailedOnlyFilter(): void {
    this.transcriptInspectFilter =
      this.transcriptInspectFilter === 'failed' ? 'all' : 'failed';
    this.onTranscriptFilterChanged();
  }

  private clearTranscriptFilter(): void {
    if (this.transcriptInspectFilter === 'all') return;
    this.transcriptInspectFilter = 'all';
    this.onTranscriptFilterChanged();
  }

  // Keep the replay cursor valid after the visible set changes, then snap the
  // view to the first matching message.
  private onTranscriptFilterChanged(): void {
    const messages = this.getVisibleReplayMessages();
    this.replayIndex = Math.min(
      this.replayIndex,
      Math.max(messages.length - 1, 0)
    );
    if (messages.length) {
      this.replayIndex = 0;
      this.requestReplayCurrentEventDetail(messages[0]);
    }
    this.scrollReplayToCurrentMessage();
  }

  private mergeReplayEvents(
    ...eventLists: FlowGatewayEvent[][]
  ): FlowGatewayEvent[] {
    const byId = new Map<string, FlowGatewayEvent>();
    for (const event of eventLists.flat()) {
      byId.set(event.id, { ...byId.get(event.id), ...event });
    }
    return Array.from(byId.values()).sort(
      (left, right) =>
        parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime() -
        parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime()
    );
  }

  private getReplayEventMarkers(
    messages: ReplayMessage[]
  ): ReplayEventMarker[] {
    const markers: ReplayEventMarker[] = [];
    const seenEventIds = new Set<string>();
    messages.forEach((message, index) => {
      if (!message.event || seenEventIds.has(message.event.id)) return;
      seenEventIds.add(message.event.id);
      const role = message.role || message.source || 'message';
      markers.push({
        id: message.event.id,
        index,
        kind: this.getReplayMarkerKind(message.event, role),
        role,
        title: message.title,
        timestamp: message.timestamp,
        failed: this.eventIsFailure(message.event),
      });
    });
    this.getSupportingActivity()
      .filter(
        (item) =>
          item.activity_type.toLowerCase().includes('tool') ||
          item.title.toLowerCase().includes('tool')
      )
      .forEach((item) => {
        const timestamp = item.timestamp || null;
        const itemTime = parseUTCDate(
          timestamp || '1970-01-01T00:00:00Z'
        ).getTime();
        let nearestIndex = 0;
        let nearestDistance = Number.POSITIVE_INFINITY;
        messages.forEach((message, index) => {
          const messageTime = parseUTCDate(
            message.timestamp || '1970-01-01T00:00:00Z'
          ).getTime();
          const distance = Math.abs(messageTime - itemTime);
          if (distance < nearestDistance) {
            nearestDistance = distance;
            nearestIndex = index;
          }
        });
        markers.push({
          id: item.api_usage_id || `activity:${item.timestamp}:${item.title}`,
          index: nearestIndex,
          kind: 'tool',
          role: 'tool',
          title: item.title || 'Tool call',
          timestamp,
          failed: String(item.status || '')
            .toLowerCase()
            .includes('fail'),
        });
      });
    return markers;
  }

  private getReplayMarkerKind(
    event: FlowGatewayEvent,
    role: string
  ): ReplayMarkerKind {
    const type = event.type.toLowerCase();
    const payload = event.payload || {};
    if (payload.tool_name || type.includes('tool')) return 'tool';
    const normalized = role.toLowerCase();
    if (normalized.includes('system')) return 'system';
    if (normalized.includes('developer') || normalized.includes('tool')) {
      return 'developer';
    }
    if (normalized.includes('assistant') || normalized.includes('agent')) {
      return 'agent';
    }
    return 'user';
  }

  private stopReplay(): void {
    if (this.replayTimer !== null) {
      window.clearInterval(this.replayTimer);
      this.replayTimer = null;
    }
  }

  /** Play or pause from a host's header. Returns whether it now plays. */
  public togglePlayback(): boolean {
    if (this.replayActive) this.pauseReplay();
    else this.startReplay();
    return this.replayActive;
  }

  private announcePlayback(): void {
    this.dispatchEvent(
      new CustomEvent('replay-playback', {
        detail: { playing: this.replayActive },
        bubbles: true,
        composed: true,
      })
    );
  }

  private startReplay(): void {
    this.requestReplayMetadata();
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) return;
    this.userScrollingReplay = false;
    this.resumeReplayAfterScroll = false;
    this.replayActive = true;
    this.replayIndex = Math.min(
      Math.max(this.replayIndex, 0),
      messages.length - 1
    );
    this.stopReplay();
    this.replayTimer = window.setInterval(() => {
      if (this.replayIndex >= messages.length - 1) {
        this.stopReplay();
        this.replayActive = false;
        this.announcePlayback();
        return;
      }
      const nextIndex = this.replayIndex + 1;
      this.replayIndex = nextIndex;
      this.requestReplayCurrentEventDetail(messages[nextIndex]);
      if (this.summarizeVisibleContent) {
        const nextMessage = messages[nextIndex - 1];
        if (
          nextMessage?.event &&
          this.eventNeedsSummary(nextMessage.event) &&
          !this.interactionSummaries[nextMessage.event.id] &&
          !this.loadingInteractionSummaries.has(nextMessage.event.id)
        ) {
          this.requestInteractionSummary(nextMessage.event);
        }
      }
    }, this.replaySpeedMs);
    this.announcePlayback();
  }

  private pauseReplay(): void {
    this.stopReplay();
    this.replayActive = false;
    this.resumeReplayAfterScroll = false;
    this.announcePlayback();
  }

  private initializeReplayView(): void {
    this.requestReplayMetadata();
    const messages = this.getVisibleReplayMessages();
    this.replayIndex = this.getInitialReplayIndex(messages);
    this.optimizeFromIndex = 0;
    this.optimizeToIndex = Math.max(messages.length - 1, 0);
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
  }

  private stepReplay(delta: number): void {
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) return;
    if (delta < 0 && this.replayIndex === 0 && this.hasMoreEvents) {
      this.requestMoreEvents();
      return;
    }
    this.replayIndex = Math.min(
      Math.max(this.replayIndex + delta, 0),
      messages.length - 1
    );
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
  }

  private jumpReplayToBoundary(boundary: 'start' | 'end'): void {
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) return;
    this.replayIndex = boundary === 'start' ? 0 : messages.length - 1;
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
  }

  private jumpReplayTo(index: number): void {
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) return;
    this.replayIndex = Math.min(Math.max(index, 0), messages.length - 1);
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
    if (this.summarizeVisibleContent) {
      const message = messages[this.replayIndex];
      if (
        message?.event &&
        this.messageShouldUseEventSummary(message) &&
        !this.interactionSummaries[message.event.id] &&
        !this.loadingInteractionSummaries.has(message.event.id)
      ) {
        this.requestInteractionSummary(message.event);
      }
    }
  }

  private requestReplayCurrentEventDetail(message?: ReplayMessage): void {
    if (!message?.event || this.eventDetails[message.event.id]) return;
    if (getGatewayEventPreviewMessages(message.event).length) return;
    if (this.loadingEventDetails.has(message.event.id)) return;
    this.requestEventDetail(message.event);
  }

  /**
   * Replay opens where the terminal scrollback starts: the first prompt a
   * person typed. System, developer, AGENTS.md and environment messages
   * (Session context) and hook-injected segments are skipped.
   */
  private getInitialReplayIndex(messages: ReplayMessage[]): number {
    if (!messages.length) return 0;
    if (this.replayReversed) return 0;
    const first = messages.findIndex((message) => {
      const role = (message.role || '').toLowerCase();
      if (role !== 'user' || !message.text) return false;
      const text = stripWrapperTags(message.text);
      if (matchInjectedSegment(text)) return false;
      return !isSessionContextMessage({
        type: 'message',
        key: message.key,
        kind: 'user_prompt',
        role,
        text,
        timestamp: message.timestamp,
        event: null,
      });
    });
    return first >= 0 ? first : messages.length - 1;
  }

  private setReplayReversed(reversed: boolean): void {
    if (this.replayReversed === reversed) return;
    const currentMessage = this.getVisibleReplayMessages()[this.replayIndex];
    this.replayReversed = reversed;
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) {
      this.replayIndex = 0;
      return;
    }
    const nextIndex = currentMessage
      ? messages.findIndex((message) => message.key === currentMessage.key)
      : -1;
    this.replayIndex =
      nextIndex >= 0 ? nextIndex : this.getInitialReplayIndex(messages);
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
  }

  // The effective optimization scope. optimizeToIndex defaults to 0 (unset);
  // treat that as "the whole session" to match the end slider, which displays
  // `optimizeToIndex || lastIndex`. Without this the slider looks full but the
  // scope is just event 0, so Generate analyzes a single event and returns
  // nothing — the reason the optimize view appeared to do nothing by default.
  private getEffectiveOptimizeBounds(messages = this.getReplayMessages()): {
    fromIndex: number;
    toIndex: number;
  } {
    const lastIndex = Math.max(messages.length - 1, 0);
    const effectiveTo =
      this.optimizeToIndex > 0 ? this.optimizeToIndex : lastIndex;
    const lo = Math.min(this.optimizeFromIndex, effectiveTo);
    const hi = Math.max(this.optimizeFromIndex, effectiveTo);
    return {
      fromIndex: Math.min(Math.max(lo, 0), lastIndex),
      toIndex: Math.min(Math.max(hi, 0), lastIndex),
    };
  }

  private requestOptimization(regenerate = false): void {
    const messages = this.getReplayMessages();
    const { fromIndex, toIndex } = this.getEffectiveOptimizeBounds(messages);
    const sourceKinds = Array.from(this.optimizeSources);
    this.dispatchEvent(
      new CustomEvent('session-optimization-requested', {
        detail: {
          regenerate,
          modelId: this.getSelectedOptimizationModel()?.id || null,
          fromIndex,
          toIndex,
          sourceKinds,
          eventIds: this.getOptimizationEvents(messages).map(
            (event) => event.id
          ),
        },
        bubbles: true,
        composed: true,
      })
    );
  }

  /**
   * Models Preloop can actually run optimization with. Principal-bound OAuth
   * credentials (Claude Code / Codex subscriptions) only authorize their
   * owner's interactive traffic, so they fail server-side and must never be
   * auto-selected.
   */
  private getSelectableOptimizationModels(): AIModel[] {
    return this.availableModels.filter(
      (model) => model.supports_server_side_generation !== false
    );
  }

  private getDefaultOptimizationModel(): AIModel | null {
    const selectable = this.getSelectableOptimizationModels();
    return (
      selectable.find((model) => model.is_default) || selectable[0] || null
    );
  }

  private getSelectedOptimizationModel(): AIModel | null {
    if (this.optimizeModelId) {
      const selected = this.getSelectableOptimizationModels().find(
        (model) => model.id === this.optimizeModelId
      );
      if (selected) return selected;
    }
    return this.getDefaultOptimizationModel();
  }

  private renderOptimizationRangeMarkers(messages: ReplayMessage[]) {
    const eventMarkers = this.getReplayEventMarkers(messages);
    return html`
      <div class="optimize-range-markers" aria-hidden="true">
        ${eventMarkers.map((marker, markerIndex) => {
          const markerPercent = this.getReplayPositionPercent(
            markerIndex,
            eventMarkers.length
          );
          return html`
            <span
              class="optimize-range-marker ${marker.kind} ${
                marker.failed ? 'failed' : ''
              }"
              style=${`left: ${markerPercent}%;`}
              title=${`${this.formatDateTime(marker.timestamp)} - ${marker.title}`}
            ></span>
            ${
              this.shouldShowTimelineLabel(markerIndex, eventMarkers.length)
                ? html`
                    <span
                      class="optimize-range-label"
                      style=${`left: ${markerPercent}%;`}
                      title=${this.formatDateTime(marker.timestamp)}
                    >
                      ${this.formatTimelineLabel(marker.timestamp)}
                    </span>
                  `
                : nothing
            }
          `;
        })}
      </div>
    `;
  }

  private getOptimizationEvents(
    messages = this.getReplayMessages()
  ): FlowGatewayEvent[] {
    const { fromIndex, toIndex } = this.getEffectiveOptimizeBounds(messages);
    const byId = new Map<string, FlowGatewayEvent>();
    messages.slice(fromIndex, toIndex + 1).forEach((message) => {
      if (!message.event) return;
      const kind = this.getReplayMarkerKind(
        message.event,
        message.role || message.source || 'message'
      );
      if (!this.optimizeSources.has(kind)) return;
      byId.set(message.event.id, message.event);
    });
    return Array.from(byId.values());
  }

  private toggleReplaySource(kind: ReplayMarkerKind): void {
    const next = new Set(this.visibleReplayKinds);
    if (next.has(kind)) {
      next.delete(kind);
    } else {
      next.add(kind);
    }
    if (!next.size) {
      next.add(kind);
    }
    this.visibleReplayKinds = next;
    const messages = this.getVisibleReplayMessages();
    this.replayIndex = Math.min(
      this.replayIndex,
      Math.max(messages.length - 1, 0)
    );
    this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
  }

  private toggleOptimizationSource(kind: ReplayMarkerKind): void {
    const next = new Set(this.optimizeSources);
    if (next.has(kind)) {
      next.delete(kind);
    } else {
      next.add(kind);
    }
    if (!next.size) {
      next.add(kind);
    }
    this.optimizeSources = next;
  }

  private handleOptimizationSelected(
    suggestion: SessionOptimizationSuggestion
  ): void {
    // Wire the typed action buttons that the optimization panel emits. These
    // previously fell through to local replay tricks and did nothing useful.
    const action = suggestion.action;
    if (action?.type === 'open_events') {
      const params = action.params || {};
      const eventIds = Array.isArray(params.event_ids)
        ? (params.event_ids as string[])
        : suggestion.evidenceEventIds || [];
      const failedOnly = Boolean(params.failed_only ?? !eventIds.length);
      this.dispatchEvent(
        new CustomEvent('session-inspect-requests', {
          detail: { eventIds, failedOnly, suggestion },
          bubbles: true,
          composed: true,
        })
      );
      return;
    }
    if (action?.type === 'set_budget') {
      this.dispatchEvent(
        new CustomEvent('session-create-budget', {
          detail: { action, suggestion, session: this.session },
          bubbles: true,
          composed: true,
        })
      );
      return;
    }

    this.optimizeControlsOpen = true;
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) return;

    if (suggestion.evidenceEventIds?.length) {
      const evidenceIds = new Set(suggestion.evidenceEventIds);
      this.visibleReplayKinds = new Set(REPLAY_MARKER_KINDS);
      const allMessages = this.getReplayMessages();
      const evidenceIndex = allMessages.findIndex((message) =>
        evidenceIds.has(message.event?.id || '')
      );
      if (evidenceIndex >= 0) {
        this.replayIndex = evidenceIndex;
        this.requestReplayCurrentEventDetail(allMessages[evidenceIndex]);
        return;
      }
    }

    if (suggestion.id === 'fix-failures') {
      this.visibleReplayKinds = new Set(REPLAY_MARKER_KINDS);
      const allMessages = this.getReplayMessages();
      const failedIndex = allMessages.findIndex((message) =>
        this.eventIsFailure(message.event)
      );
      if (failedIndex >= 0) {
        this.replayIndex = failedIndex;
        this.requestReplayCurrentEventDetail(allMessages[failedIndex]);
      }
      return;
    }

    if (
      suggestion.id === 'trim-context' ||
      suggestion.actionLabel.toLowerCase().includes('context')
    ) {
      this.optimizeSources = new Set(['user', 'system', 'developer', 'tool']);
      this.visibleReplayKinds = new Set([
        'user',
        'system',
        'developer',
        'tool',
      ]);
      this.replayIndex = 0;
      this.requestReplayCurrentEventDetail(this.getVisibleReplayMessages()[0]);
      return;
    }

    if (suggestion.actionLabel.toLowerCase().includes('raw')) {
      this.requestReplayCurrentEventDetail(messages[this.replayIndex]);
    }
  }

  private ensureOptimizationBounds(messages: ReplayMessage[]): void {
    if (!messages.length) {
      this.optimizeFromIndex = 0;
      this.optimizeToIndex = 0;
      return;
    }
    const lastIndex = messages.length - 1;
    this.optimizeFromIndex = Math.min(
      Math.max(this.optimizeFromIndex, 0),
      lastIndex
    );
    this.optimizeToIndex =
      this.optimizeToIndex > 0
        ? Math.min(Math.max(this.optimizeToIndex, 0), lastIndex)
        : lastIndex;
  }

  private getReplayPositionPercent(index: number, markerCount: number): number {
    if (markerCount <= 1) return 0;
    return (index / (markerCount - 1)) * 100;
  }

  private shouldShowTimelineLabel(index: number, markerCount: number): boolean {
    if (markerCount <= 2) return true;
    if (index === 0 || index === markerCount - 1) return true;
    const interval = Math.max(1, Math.ceil(markerCount / 3));
    if (index % interval !== 0) return false;
    // A middle label too close to either end label overlaps it (C-D16).
    const position = index / (markerCount - 1);
    return position >= 0.25 && position <= 0.75;
  }

  private getReplayIndexFromScroll(
    scrollport: HTMLElement,
    messageCount: number
  ): number {
    if (messageCount <= 1) return 0;
    return Math.min(
      Math.max(
        Math.round(scrollport.scrollTop / ESTIMATED_REPLAY_MESSAGE_HEIGHT),
        0
      ),
      Math.max(messageCount - 1, 0)
    );
  }

  private scrollReplayToCurrentMessage(): void {
    if (!this.replayViewActive) return;
    if (this.userScrollingReplay) return;
    if (this.suppressNextReplayAutoScroll) {
      this.suppressNextReplayAutoScroll = false;
      return;
    }
    this.updateComplete.then(() => {
      const scrollport = this.renderRoot.querySelector(
        '.replay-scrollport'
      ) as HTMLElement | null;
      if (!scrollport) return;
      this.autoScrollingReplay = true;
      const targetTop = Math.max(
        0,
        this.replayIndex * ESTIMATED_REPLAY_MESSAGE_HEIGHT -
          scrollport.clientHeight * 0.35
      );
      scrollport.scrollTo({ top: targetTop, behavior: 'auto' });
      window.setTimeout(() => {
        this.autoScrollingReplay = false;
      }, 450);
    });
  }

  /** Wheel, touch, keys or a press: the scroll that follows is a person's. */
  private readonly markReplayGesture = (event: Event): void => {
    this.replayGestureAt = performance.now();
    if (event.type !== 'mousedown') return;
    this.replayPressed = true;
    window.addEventListener(
      'mouseup',
      () => {
        this.replayPressed = false;
        this.replayGestureAt = performance.now();
      },
      { once: true, capture: true }
    );
  };

  private syncReplayTimeFromScroll(): void {
    if (!this.replayViewActive || this.autoScrollingReplay) return;
    // Late layout and earlier pages also scroll the box. Only a person's
    // scroll may stop the playback; a fling keeps itself alive.
    const now = performance.now();
    if (!this.replayPressed && now - this.replayGestureAt > 1000) return;
    this.replayGestureAt = now;
    this.userScrollingReplay = true;
    if (this.replayActive) {
      this.resumeReplayAfterScroll = true;
    }
    this.stopReplay();
    this.replayActive = false;
    if (this.replayScrollSyncTimer !== null) {
      window.clearTimeout(this.replayScrollSyncTimer);
    }
    this.replayScrollSyncTimer = window.setTimeout(() => {
      this.replayScrollSyncTimer = null;
      const scrollport = this.renderRoot.querySelector(
        '.replay-scrollport'
      ) as HTMLElement | null;
      if (!scrollport) {
        this.userScrollingReplay = false;
        return;
      }
      if (scrollport.scrollTop < 480) {
        this.requestMoreEvents();
      }
      const messages = this.getVisibleReplayMessages();
      const closestIndex = this.getReplayIndexFromScroll(
        scrollport,
        messages.length
      );
      if (closestIndex !== this.replayIndex) {
        this.suppressNextReplayAutoScroll = true;
        this.jumpReplayTo(closestIndex);
      }
      this.userScrollingReplay = false;
      if (this.resumeReplayAfterScroll) {
        this.resumeReplayAfterScroll = false;
        this.startReplay();
      }
    }, REPLAY_SCROLL_RESUME_DELAY_MS);
  }

  private messageShouldUseEventSummary(message: ReplayMessage): boolean {
    if (!message.event) return false;
    return (
      (message.text || '').length > 420 || this.eventNeedsSummary(message.event)
    );
  }

  private renderRawGatewayEvent(event: FlowGatewayEvent) {
    return html`<preloop-gateway-event
      .event=${event}
      .expanded=${this.rawEventExpansion.get(event.id) ?? true}
      @gateway-event-expand=${(e: CustomEvent) => {
        this.rawEventExpansion = new Map(this.rawEventExpansion).set(
          event.id,
          e.detail.expanded
        );
      }}
    ></preloop-gateway-event>`;
  }

  private renderProgressiveEvent(event: FlowGatewayEvent) {
    const messages = getGatewayEventPreviewMessages(event);
    const userRequest = getGatewayEventUserRequest(event);
    const detail = this.eventDetails[event.id];
    const fullRequestMessages = detail ? this.getRequestMessages(detail) : [];
    const expandedMessages = fullRequestMessages.length
      ? fullRequestMessages
      : detail
        ? getGatewayEventPreviewMessages(detail).map((message, index) => ({
            ...message,
            key: `${event.id}:detail:${index}`,
          }))
        : messages.map((message, index) => ({
            ...message,
            key: `${event.id}:preview:${index}`,
          }));
    const canLoadMore =
      this.rawPayloads &&
      !detail &&
      (Boolean(event.payload?.capture_policy?.conversation_preview_available) ||
        expandedMessages.length === 0);
    const summary = this.interactionSummaries[event.id];
    const showSummary =
      this.summarizeVisibleContent &&
      summary &&
      this.eventNeedsSummary(event) &&
      !this.fullTextEventIds.has(event.id);

    return html`
      <div
        class="timeline-event ${
          this.eventNeedsSummary(event) ? 'summary-candidate' : ''
        }"
        data-event-id=${event.id}
      >
        <div class="event-header">
          <div>
            <div class="event-title">${this.getEventTitle(event)}</div>
            <div class="event-meta">
              ${this.formatTime(event.timestamp)} ·
              ${formatNumber(event.payload?.total_tokens as number)} tokens
              ${this.hideCost ? nothing : html` · ${formatCost(this.getEventEstimatedCost(event))}`}
            </div>
          </div>
          <sl-badge variant=${this.getOutcomeVariant(event)} pill>
            ${event.payload?.outcome || 'event'}
          </sl-badge>
        </div>
        ${
          showSummary
            ? html`
                <div class="summary-replacement">
                  <div class="event-title">${summary.title}</div>
                  <div class="summary-text">${summary.summary}</div>
                  ${
                    summary.key_points.length
                      ? html`
                          <ul class="summary-points">
                            ${summary.key_points.map(
                              (point) => html`<li>${point}</li>`
                            )}
                          </ul>
                        `
                      : nothing
                  }
                  <div class="detail-actions">
                    <sl-button
                      size="small"
                      @click=${() => this.toggleEventFullText(event.id)}
                    >
                      Show full text
                    </sl-button>
                  </div>
                </div>
              `
            : html`
                ${
                  userRequest
                    ? html`<div class="preview">${userRequest}</div>`
                    : canLoadMore
                      ? html`
                          <div class="preview">
                            Message preview is available on demand. Load details
                            to inspect the captured request without flooding the
                            timeline.
                          </div>
                        `
                      : html`<div class="preview">
                          No user-request preview captured.
                        </div>`
                }
                ${
                  summary && this.fullTextEventIds.has(event.id)
                    ? html`
                        <div class="detail-actions">
                          <sl-button
                            size="small"
                            @click=${() => this.toggleEventFullText(event.id)}
                          >
                            Show summary
                          </sl-button>
                        </div>
                      `
                    : nothing
                }
              `
        }
        <div class="segment-grid">
          <sl-details>
            <div slot="summary" class="segment-title">
              ${
                expandedMessages.length
                  ? `Request messages (${expandedMessages.length})`
                  : 'Request messages available after loading details'
              }
            </div>
            ${
              expandedMessages.length
                ? html`
                    <div class="message-list">
                      ${expandedMessages.map((message) =>
                        this.renderMessage(message, 'chat', message.key)
                      )}
                    </div>
                  `
                : html`
                    <div class="segment">
                      <div class="event-meta">
                        The compact event list keeps large request/response
                        payloads out of the initial render. Use the details
                        button below when you need the full captured
                        conversation.
                      </div>
                    </div>
                  `
            }
          </sl-details>
          <sl-details>
            <div slot="summary" class="segment-title">
              Token and transport details
            </div>
            <div class="segment">
              <div class="event-meta">
                Endpoint:
                ${
                  event.payload?.endpoint_kind ||
                  event.payload?.endpoint ||
                  'n/a'
                }
              </div>
              <div class="event-meta">
                HTTP: ${event.payload?.method || 'POST'}
                ${event.payload?.status_code || ''}
              </div>
              <div class="event-meta">
                Prompt ${formatNumber(event.payload?.prompt_tokens as number)} ·
                Completion
                ${formatNumber(event.payload?.completion_tokens as number)}
              </div>
            </div>
          </sl-details>
        </div>
        ${
          this.rawPayloads
            ? html`
                <div class="detail-actions">
                  <sl-button
                    size="small"
                    ?loading=${this.loadingEventDetails.has(event.id)}
                    @click=${() => this.requestEventDetail(event)}
                  >
                    Load raw event
                  </sl-button>
                </div>
                ${
                  detail
                    ? html`
                        <div class="raw-event-container">
                          ${this.renderRawGatewayEvent(detail)}
                        </div>
                      `
                    : nothing
                }
              `
            : nothing
        }
      </div>
    `;
  }

  private renderMessage(
    message: FlowGatewayConversationPreviewMessage,
    mode: 'chat',
    key = ''
  ) {
    const role = message.role || message.source || 'message';
    const fullText = this.normalizeMessageText(message);
    const channelLabel = this.getMessageChannelLabel(message);
    const displayText = fullText
      ? fullText
      : message.redacted
        ? 'Content redacted by capture policy.'
        : 'No text content captured.';
    const isLong = displayText.length > 1800;
    const isExpanded = key ? this.expandedMessageKeys.has(key) : false;
    const text =
      isLong && !isExpanded ? `${displayText.slice(0, 1800)}...` : displayText;
    const className = `${mode}-message ${role}`;
    return html`
      <div class=${className}>
        <div class="message-role">
          ${role}
          ${
            message.truncated || hasTruncationMarker(fullText)
              ? html`<sl-badge variant="warning" pill>Truncated</sl-badge>`
              : nothing
          }
          ${
            message.redacted
              ? html`<sl-badge variant="warning" pill>Redacted</sl-badge>`
              : nothing
          }
        </div>
        ${this.renderMessageText(text, message)}
        ${
          channelLabel
            ? html`<div class="message-footer">${channelLabel}</div>`
            : nothing
        }
        ${
          isLong
            ? html`
                <div class="detail-actions">
                  <sl-button
                    size="small"
                    @click=${() => this.toggleMessage(key)}
                  >
                    ${isExpanded ? 'Collapse message' : 'Show full message'}
                  </sl-button>
                </div>
              `
            : nothing
        }
      </div>
    `;
  }

  private normalizeMessageText(
    message: FlowGatewayConversationPreviewMessage
  ): string | null {
    const text = message.text?.trim();
    if (!text) return null;

    const parsed = this.tryParseJSON(text);
    if (!parsed) return text;

    const extracted = this.extractTextFromUnknown(parsed);
    return extracted || text;
  }

  private tryParseJSON(value: string): unknown | null {
    const trimmed = value.trim();
    if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null;
    try {
      return JSON.parse(trimmed);
    } catch {
      return null;
    }
  }

  private extractTextFromUnknown(value: unknown): string | null {
    if (typeof value === 'string') return value.trim() || null;
    if (!value || typeof value !== 'object') return null;
    if (Array.isArray(value)) {
      return value
        .map((item) => this.extractTextFromUnknown(item))
        .filter(Boolean)
        .join('\n\n')
        .trim();
    }

    const record = value as Record<string, unknown>;
    for (const key of [
      'text',
      'message',
      'body',
      'content',
      'command',
      'prompt',
      'input',
    ]) {
      const extracted = this.extractTextFromUnknown(record[key]);
      if (extracted) return extracted;
    }

    const post = record.post as Record<string, unknown> | undefined;
    const postText = this.extractTextFromUnknown(post?.message ?? post?.text);
    if (postText) return postText;

    return null;
  }

  private getMessageChannelLabel(
    message: FlowGatewayConversationPreviewMessage
  ): string | null {
    const record = message as Record<string, unknown>;
    const raw =
      record.channel ||
      record.channel_name ||
      record.channelName ||
      record.source_channel ||
      record.integration ||
      record.platform ||
      record.source;
    if (typeof raw !== 'string' || !raw.trim()) return null;
    const channel = raw.trim();
    if (channel === message.role) return null;
    return `via ${channel}`;
  }

  private getCharacterLabel(role: string): string {
    const normalized = role.toLowerCase();
    if (normalized.includes('developer') || normalized.includes('tool')) {
      return 'Developer';
    }
    if (normalized.includes('assistant') || normalized.includes('agent')) {
      return 'Agent';
    }
    if (normalized.includes('system')) return 'System';
    return 'User';
  }

  private getReplayMessageFullText(message: ReplayMessage): string | null {
    if (!message.event || message.eventMessageIndex === null) return null;
    const detail = this.eventDetails[message.event.id];
    if (!detail) return null;
    return (
      this.getRequestMessages(detail)[message.eventMessageIndex]?.text || null
    );
  }

  private getEventTotalTokens(event: FlowGatewayEvent | null): number {
    if (!event) return 0;
    return Number(event.payload?.total_tokens || 0);
  }

  private getEventEstimatedCost(event: FlowGatewayEvent | null): number | null {
    return this.hideCost ? null : sessionCost(event?.payload);
  }

  // Read prompt-cache hits robustly across providers. Checks, in order:
  // OpenAI usage_details.prompt_tokens_details.cached_tokens, the same nested
  // under the payload root, then Anthropic cache_read_input_tokens (nested then
  // root). Returns null when no cache field is present (older captures) so the
  // header can omit the annotation gracefully.
  private getEventCachedTokens(event: FlowGatewayEvent | null): number | null {
    if (!event) return null;
    const payload = (event.payload || {}) as Record<string, unknown>;
    const usageDetails = (payload.usage_details ?? null) as Record<
      string,
      unknown
    > | null;
    const candidates: Array<unknown> = [
      (usageDetails?.prompt_tokens_details as Record<string, unknown>)
        ?.cached_tokens,
      (payload.prompt_tokens_details as Record<string, unknown>)?.cached_tokens,
      usageDetails?.cache_read_input_tokens,
      payload.cache_read_input_tokens,
    ];
    for (const candidate of candidates) {
      if (candidate === null || candidate === undefined) continue;
      const value = Number(candidate);
      if (Number.isFinite(value) && value > 0) return value;
    }
    return null;
  }

  private getEventOutcome(event: FlowGatewayEvent | null): string {
    if (!event) return 'unknown';
    return String(event.payload?.outcome || event.payload?.status || 'unknown');
  }

  private getEventStatusCode(event: FlowGatewayEvent | null): number | null {
    if (!event) return null;
    const statusCode = Number(event.payload?.status_code);
    return Number.isFinite(statusCode) && statusCode > 0 ? statusCode : null;
  }

  private eventIsFailure(event: FlowGatewayEvent | null): boolean {
    const outcome = this.getEventOutcome(event).toLowerCase();
    const statusCode = this.getEventStatusCode(event);
    return (
      outcome.includes('fail') ||
      outcome.includes('error') ||
      outcome.includes('denied') ||
      Boolean(statusCode && statusCode >= 400)
    );
  }

  private renderMessageMetrics(message: ReplayMessage) {
    if (!message.event) return nothing;
    const totalTokens = this.getEventTotalTokens(message.event);
    const estimatedCost = this.getEventEstimatedCost(message.event);
    const outcome = this.getEventOutcome(message.event);
    const statusCode = this.getEventStatusCode(message.event);
    const apiUsageId =
      typeof message.event.payload?.api_usage_id === 'string'
        ? message.event.payload.api_usage_id
        : null;
    const upstreamRequestId =
      typeof message.event.payload?.upstream_request_id === 'string'
        ? message.event.payload.upstream_request_id
        : null;
    const gatewayAttempt = Number(message.event.payload?.gateway_attempt || 1);
    const isRetry = Boolean(message.event.payload?.is_retry);
    const retryOfApiUsageId =
      typeof message.event.payload?.retry_of_api_usage_id === 'string'
        ? message.event.payload.retry_of_api_usage_id
        : null;
    const outcomeClass = this.eventIsFailure(message.event)
      ? 'danger'
      : outcome === 'success'
        ? 'success'
        : 'warning';
    return html`
      <div class="message-metrics">
        <!-- The badge a reader sees on every model request in the transcript:
             it says what happened ("Succeeded"), not the enum the gateway
             stored ("success"). -->
        <span class="metric-pill ${outcomeClass}">
          ${statusCode ? `${statusCode} ` : ''}${outcomeLabel(gatewayOutcome(outcome, message.event.payload))}
        </span>
        <span class="metric-pill">${formatNumber(totalTokens)} tokens</span>
        ${this.hideCost ? nothing : html`<span class="metric-pill">${formatCost(estimatedCost)}</span>`}
        ${
          isRetry || gatewayAttempt > 1
            ? html`<span
                class="metric-pill warning"
                title=${
                  retryOfApiUsageId
                    ? `Retry of usage ${retryOfApiUsageId}`
                    : 'Gateway retry attempt'
                }
                >retry #${gatewayAttempt}</span
              >`
            : nothing
        }
        ${
          apiUsageId
            ? html`<span class="metric-pill" title=${apiUsageId}
                >usage ${apiUsageId.slice(0, 8)}</span
              >`
            : nothing
        }
        ${
          upstreamRequestId
            ? html`<span class="metric-pill" title=${upstreamRequestId}
                >upstream ${upstreamRequestId.slice(0, 8)}</span
              >`
            : nothing
        }
      </div>
    `;
  }

  private renderReplayMessage(
    message: ReplayMessage,
    isCurrent: boolean,
    index: number
  ) {
    const role = message.role || message.source || 'message';
    const character = this.getCharacterLabel(role);
    const messageEvent = message.event;
    const isLazyMetadata =
      message.source === 'metadata' &&
      messageEvent !== null &&
      !this.eventDetails[messageEvent.id] &&
      !getGatewayEventPreviewMessages(messageEvent).length;
    if (isLazyMetadata && messageEvent) {
      const eventId = messageEvent.id;
      return html`
        <div
          class="replay-message ${
            index <= this.replayIndex ? 'played' : ''
          } ${isCurrent ? 'current' : ''}"
          data-replay-index=${String(index)}
        >
          <div
            class="chat-message metadata replay-detail-placeholder"
            data-event-id=${eventId}
          >
            <sl-spinner></sl-spinner>
            <div>
              <div class="message-role">Loading event content</div>
              <div class="event-meta">
                ${this.formatDateTime(message.timestamp)} · ${message.title}
              </div>
              ${this.renderMessageMetrics(message)}
            </div>
          </div>
        </div>
      `;
    }
    const detailedText = this.getReplayMessageFullText(message);
    let fullText = 'No text content captured.';
    if (detailedText) {
      fullText = detailedText;
    } else if (message.text) {
      fullText = message.text;
    } else if (message.redacted) {
      fullText = 'Content redacted by capture policy.';
    }
    const summary =
      message.event && this.messageShouldUseEventSummary(message)
        ? this.interactionSummaries[message.event.id]
        : null;
    const showFull = this.fullTextEventIds.has(message.key);
    const showSummary =
      summary &&
      this.summarizeVisibleContent &&
      !showFull &&
      this.messageShouldUseEventSummary(message);
    const isLong = fullText.length > MESSAGE_PREVIEW_CHARS;
    const shouldTruncate = isLong && !showSummary && !showFull;
    // #8 progressive reveal: once "Show full message" is clicked, reveal the
    // body in chunks instead of dumping everything at once. The revealed length
    // is tracked per-message in revealedMessageChars; absent => first chunk.
    const revealLength = showFull
      ? Math.min(
          this.revealedMessageChars.get(message.key) ??
            MESSAGE_REVEAL_CHUNK_CHARS,
          fullText.length
        )
      : 0;
    const hasMoreToReveal = showFull && revealLength < fullText.length;
    const remainingChars = fullText.length - revealLength;
    const nextRevealChars = Math.min(
      MESSAGE_REVEAL_CHUNK_CHARS,
      remainingChars
    );
    let visibleText = fullText;
    if (shouldTruncate) {
      visibleText = `${fullText.slice(0, MESSAGE_PREVIEW_CHARS)}...`;
    } else if (showFull && hasMoreToReveal) {
      visibleText = `${fullText.slice(0, revealLength)}...`;
    }
    const className = `chat-message ${role} ${this.eventIsFailure(message.event) ? 'failed' : ''}`;

    return html`
      <div
        class="replay-message ${
          index <= this.replayIndex ? 'played' : ''
        } ${isCurrent ? 'current' : ''}"
        data-replay-index=${String(index)}
      >
        ${
          showSummary
            ? html`
                <div class="summary-card">
                  <div class="character-row">
                    <span class="character-avatar"
                      >${character.slice(0, 1)}</span
                    >
                    <div>
                      <div class="event-title">${character}</div>
                      <div class="event-meta">
                        <span title=${this.formatDateTime(message.timestamp)}>
                          ${this.formatTime(message.timestamp)}
                        </span>
                        · ${message.title}
                      </div>
                      ${this.renderMessageMetrics(message)}
                    </div>
                  </div>
                  <div class="summary-text">${summary.summary}</div>
                  <div class="detail-actions">
                    <sl-button
                      size="small"
                      @click=${() => this.showFullReplayMessage(message)}
                    >
                      Show full message
                    </sl-button>
                  </div>
                </div>
              `
            : html`
                <div class=${className}>
                  <div class="character-row">
                    <span class="character-avatar"
                      >${character.slice(0, 1)}</span
                    >
                    <div>
                      <div class="message-role">
                        ${character}
                        ${
                          shouldTruncate
                            ? html`<sl-badge variant="warning" pill
                                >Truncated</sl-badge
                              >`
                            : nothing
                        }
                        ${
                          summary && showFull
                            ? html`<sl-badge variant="primary" pill
                                >Full message</sl-badge
                              >`
                            : nothing
                        }
                      </div>
                      <div class="event-meta">
                        <span title=${this.formatDateTime(message.timestamp)}>
                          ${this.formatTime(message.timestamp)}
                        </span>
                        · ${message.title}
                      </div>
                      ${this.renderMessageMetrics(message)}
                    </div>
                  </div>
                  ${this.renderMessageText(visibleText, message)}
                  ${
                    summary || shouldTruncate || showFull
                      ? html`
                          <div class="detail-actions">
                            ${
                              summary && showFull
                                ? html`
                                    <sl-button
                                      size="small"
                                      @click=${() =>
                                        this.toggleEventFullText(message.key)}
                                    >
                                      Show summary
                                    </sl-button>
                                  `
                                : nothing
                            }
                            ${
                              shouldTruncate
                                ? html`
                                    <sl-button
                                      size="small"
                                      @click=${() =>
                                        this.showFullReplayMessage(message)}
                                    >
                                      Show full message
                                    </sl-button>
                                  `
                                : nothing
                            }
                            ${
                              hasMoreToReveal
                                ? html`
                                    <sl-button
                                      size="small"
                                      variant="primary"
                                      @click=${() =>
                                        this.revealMoreMessage(
                                          message,
                                          fullText.length
                                        )}
                                    >
                                      Show more
                                      (+${formatNumber(nextRevealChars)} chars)
                                    </sl-button>
                                    <span class="event-meta reveal-progress">
                                      ${formatNumber(revealLength)} /
                                      ${formatNumber(fullText.length)} chars ·
                                      ${formatNumber(remainingChars)} remaining
                                    </span>
                                  `
                                : nothing
                            }
                            ${
                              showFull && !summary
                                ? html`
                                    <sl-button
                                      size="small"
                                      @click=${() =>
                                        this.collapseFullReplayMessage(message)}
                                    >
                                      Show less
                                    </sl-button>
                                  `
                                : nothing
                            }
                          </div>
                        `
                      : nothing
                  }
                </div>
              `
        }
      </div>
    `;
  }

  private getAgentControlActivityMessages(): Array<
    FlowGatewayConversationPreviewMessage & {
      timestamp?: string | null;
      noteId?: string | null;
      activityId?: string | null;
    }
  > {
    return this.activity
      .filter(
        (item) =>
          ['agent_control_message', 'transcript_message'].includes(
            item.activity_type
          ) && item.summary?.trim()
      )
      .sort(compareTranscriptActivity)
      .map((item) => {
        const metadata = item.metadata ?? {};
        const role =
          typeof metadata.role === 'string' && metadata.role.trim()
            ? metadata.role
            : 'user';
        return {
          role,
          source:
            item.activity_type === 'transcript_message'
              ? 'transcript'
              : 'agent_control',
          activityId: item.activity_id,
          text: item.summary,
          timestamp: item.timestamp,
          noteId: activityNoteId(item),
        };
      });
  }

  // Label an agent-control activity turn from its role/source so an operator
  // (talk) message is never shown as a "Developer message" gateway request.
  private getActivityTurnLabel(
    message: FlowGatewayConversationPreviewMessage
  ): string {
    const role = (message.role || '').toLowerCase();
    if (role.includes('assistant') || role.includes('agent')) {
      return 'Agent message';
    }
    if (role.includes('system')) return 'System message';
    if (role.includes('developer')) return 'Developer message';
    if (message.source === 'transcript') {
      if (role === 'tool') return 'Tool result';
      if (role === 'tool_use') return 'Tool call';
      return 'User message';
    }
    return 'Operator message';
  }

  private renderTimelineLegend() {
    return html`
      <div class="timeline-legend" aria-label="Timeline marker legend">
        ${REPLAY_MARKER_LEGEND.map(
          (item) => html`
            <button
              class="legend-item toggle ${
                this.visibleReplayKinds.has(item.kind) ? '' : 'off'
              }"
              type="button"
              aria-pressed=${this.visibleReplayKinds.has(item.kind)}
              @click=${() => this.toggleReplaySource(item.kind)}
            >
              <span class="legend-swatch ${item.kind}"></span>
              ${item.label}
            </button>
          `
        )}
      </div>
    `;
  }

  private renderEventPageSentinel() {
    return this.hasMoreEvents
      ? html`<div class="event-page-sentinel" aria-hidden="true"></div>`
      : nothing;
  }

  private renderReplayControls() {
    const messages = this.getVisibleReplayMessages();
    const eventMarkers = this.getReplayEventMarkers(messages);
    const currentMessage = messages[this.replayIndex];
    const currentMarkerId = currentMessage?.event?.id || null;
    return html`
      <div class="replay-controls">
        <div class="playback-bar">
          <sl-button-group>
            <sl-button
              class="transport-button"
              size="medium"
              aria-label="Jump to start"
              title="Jump to start"
              ?disabled=${!messages.length || this.replayIndex <= 0}
              @click=${() => this.jumpReplayToBoundary('start')}
            >
              <sl-icon
                name="skip-backward-fill"
                label="Jump to start"
              ></sl-icon>
            </sl-button>
            <sl-button
              class="transport-button"
              size="medium"
              aria-label="Previous event"
              title="Previous event"
              ?disabled=${
                !messages.length ||
                (this.replayIndex <= 0 && !this.hasMoreEvents)
              }
              @click=${() => this.stepReplay(-1)}
            >
              <sl-icon name="chevron-left" label="Previous event"></sl-icon>
            </sl-button>
            <sl-button
              class="transport-button"
              size="medium"
              variant=${this.headerTransport ? 'default' : 'primary'}
              aria-label=${this.replayActive ? 'Pause' : 'Play'}
              title=${this.replayActive ? 'Pause' : 'Play'}
              ?disabled=${messages.length === 0}
              @click=${() =>
                this.replayActive ? this.pauseReplay() : this.startReplay()}
            >
              <sl-icon
                name=${this.replayActive ? 'pause-fill' : 'play-fill'}
                label=${this.replayActive ? 'Pause' : 'Play'}
              ></sl-icon>
            </sl-button>
            <sl-button
              class="transport-button"
              size="medium"
              aria-label="Next event"
              title="Next event"
              ?disabled=${
                !messages.length || this.replayIndex >= messages.length - 1
              }
              @click=${() => this.stepReplay(1)}
            >
              <sl-icon name="chevron-right" label="Next event"></sl-icon>
            </sl-button>
            <sl-button
              class="transport-button"
              size="medium"
              aria-label="Jump to end"
              title="Jump to end"
              ?disabled=${
                !messages.length || this.replayIndex >= messages.length - 1
              }
              @click=${() => this.jumpReplayToBoundary('end')}
            >
              <sl-icon name="skip-forward-fill" label="Jump to end"></sl-icon>
            </sl-button>
          </sl-button-group>
          <select
            class="speed-select-native"
            aria-label="Playback speed"
            .value=${String(this.replaySpeedMs)}
            @pointerdown=${(event: Event) => event.stopPropagation()}
            @mousedown=${(event: Event) => event.stopPropagation()}
            @click=${(event: Event) => event.stopPropagation()}
            @keydown=${(event: Event) => event.stopPropagation()}
            @change=${(event: Event) => {
              event.stopPropagation();
              this.replaySpeedMs = Number(
                (event.target as HTMLSelectElement).value || 1200
              );
              if (this.replayActive) this.startReplay();
            }}
          >
            <option value="2400">0.5x</option>
            <option value="1200">1x</option>
            <option value="600">2x</option>
            <option value="250">4x</option>
          </select>
          <sl-button
            class="reverse-button"
            size="small"
            variant=${this.replayReversed ? 'primary' : 'default'}
            title="Reverse playback from newest to oldest"
            @click=${() => this.setReplayReversed(!this.replayReversed)}
          >
            <sl-icon name="arrow-left-right" label="Reverse playback"></sl-icon>
          </sl-button>
          <div class="timeline-wrap">
            <input
              aria-label="Replay position"
              class="timeline-range"
              type="range"
              min="0"
              max=${String(Math.max(messages.length - 1, 0))}
              .value=${String(this.replayIndex)}
              ?disabled=${messages.length === 0}
              @input=${(event: Event) => {
                this.pauseReplay();
                this.jumpReplayTo(
                  Number((event.target as HTMLInputElement).value)
                );
              }}
            />
            <div class="timeline-markers">
              ${eventMarkers.map((marker, markerIndex) => {
                const markerPercent = this.getReplayPositionPercent(
                  markerIndex,
                  eventMarkers.length
                );
                return html`
                  <button
                    class="timeline-marker ${marker.kind} ${
                      marker.id === currentMarkerId ? 'current' : ''
                    } ${marker.failed ? 'failed' : ''}"
                    style=${`left: ${markerPercent}%;`}
                    title=${`${this.formatDateTime(marker.timestamp)} - ${this.getCharacterLabel(marker.role)} - ${marker.title}`}
                    aria-label=${`Seek to ${this.formatDateTime(marker.timestamp)} ${marker.title}`}
                    @click=${() => {
                      this.pauseReplay();
                      this.jumpReplayTo(marker.index);
                    }}
                  ></button>
                  ${
                    this.shouldShowTimelineLabel(
                      markerIndex,
                      eventMarkers.length
                    )
                      ? html`
                          <span
                            class="timeline-datetime-label ${
                              markerIndex === 0
                                ? 'edge-start'
                                : markerIndex === eventMarkers.length - 1
                                  ? 'edge-end'
                                  : ''
                            }"
                            style=${`left: ${markerPercent}%;`}
                            title=${this.formatDateTime(marker.timestamp)}
                          >
                            ${this.formatTimelineLabel(marker.timestamp)}
                          </span>
                        `
                      : nothing
                  }
                `;
              })}
            </div>
            <div class="timeline-label-row">
              <span class="event-meta">Start</span>
              <span class="event-meta">
                ${
                  currentMessage
                    ? html`${this.formatTime(currentMessage.timestamp)} ·
                      ${this.replayIndex + 1} / ${messages.length}`
                    : 'No replay messages'
                }
              </span>
              <span class="event-meta">End</span>
            </div>
            ${this.renderTimelineLegend()}
          </div>
        </div>
      </div>
    `;
  }

  private renderReplaySession() {
    const messages = this.getVisibleReplayMessages();
    const startIndex = Math.max(
      0,
      this.replayIndex - REPLAY_MESSAGE_WINDOW_BEFORE
    );
    const endIndex = Math.min(
      messages.length,
      this.replayIndex + REPLAY_MESSAGE_WINDOW_AFTER + 1
    );
    const visibleMessages = messages.slice(startIndex, endIndex);
    const topSpacerHeight = startIndex * ESTIMATED_REPLAY_MESSAGE_HEIGHT;
    const bottomSpacerHeight =
      (messages.length - endIndex) * ESTIMATED_REPLAY_MESSAGE_HEIGHT;
    return html`
      <div class="replay-stage">
        ${this.renderEventPageSentinel()}
        ${
          topSpacerHeight > 0
            ? html`<div
                class="replay-spacer"
                style=${`height: ${topSpacerHeight}px;`}
              ></div>`
            : nothing
        }
        ${visibleMessages.map((message, offset) =>
          this.renderReplayMessage(
            message,
            startIndex + offset === this.replayIndex,
            startIndex + offset
          )
        )}
        ${
          bottomSpacerHeight > 0
            ? html`<div
                class="replay-spacer"
                style=${`height: ${bottomSpacerHeight}px;`}
              ></div>`
            : nothing
        }
      </div>
    `;
  }

  /**
   * Lazily load the bundled example session.
   *
   * Fetched at most once per panel instance and only when the user's own
   * session has nothing to show, so a normal session never pays for the call.
   * Failures are swallowed: the example is a nicety, and the existing empty
   * state remains a correct fallback.
   */
  private async ensureExampleOptimization(): Promise<void> {
    if (this.exampleOptimizationRequested) return;
    this.exampleOptimizationRequested = true;
    this.loadingExampleOptimization = true;
    try {
      this.exampleOptimization = await getExampleSessionOptimization();
    } catch {
      this.exampleOptimization = null;
    } finally {
      this.loadingExampleOptimization = false;
    }
  }

  /** Map the wire suggestion shape onto the panel's view-model. */
  private exampleSuggestions(): SessionOptimizationSuggestion[] {
    const suggestions = this.exampleOptimization?.suggestions;
    if (!Array.isArray(suggestions)) return [];
    return suggestions.map((suggestion) => ({
      id: suggestion.id,
      title: suggestion.title,
      description: suggestion.description,
      expectedSavingsTokens: suggestion.expected_savings_tokens,
      expectedSavingsUsd: suggestion.expected_savings_usd,
      confidence: suggestion.confidence as 'low' | 'medium' | 'high',
      actionLabel: suggestion.action_label,
      evidence: suggestion.evidence,
      evidenceEventIds: suggestion.evidence_event_ids || [],
      action: null,
    }));
  }

  /**
   * Render the bundled example with an unmissable provenance label.
   *
   * The banner sits directly above the numbers so the savings figure cannot be
   * read without first reading that it is sample data.
   */
  private renderExampleOptimization() {
    const example = this.exampleOptimization;
    if (!example) return nothing;
    const suggestions = this.exampleSuggestions();
    if (!suggestions.length) return nothing;
    return html`
      <div class="example-optimization">
        <div class="example-banner">
          <sl-badge variant="primary" pill>Example</sl-badge>
          <div class="example-banner-body">
            <div class="example-banner-title">
              ${example.example_title || 'Example session'}
            </div>
            <div>${example.example_notice}</div>
          </div>
        </div>
        ${keyed(
          EXAMPLE_PANEL_KEY,
          html`<session-optimization-panel
            .events=${[]}
            .activity=${[]}
            .suggestions=${suggestions}
            .optimization=${example}
            .appliedActions=${[]}
          ></session-optimization-panel>`
        )}
        ${
          example.example_provenance
            ? html`<div class="example-provenance">
                ${example.example_provenance}
                ${example.example_pricing_note || ''}
              </div>`
            : nothing
        }
      </div>
    `;
  }

  private renderOptimizeView() {
    if (!this.optimizationEnabled || !this.session) {
      return html`<div class="empty">
        Optimization is not enabled for this view.
      </div>`;
    }
    // Async job states replace the whole drawer: 1A analyzing (indeterminate
    // progress) and 2A failed (inline alert + retry). The panel owns the
    // approved rendering; retry bubbles up to the observer as
    // 'session-optimization-retry'.
    if (
      this.optimizationJobState === 'analyzing' ||
      this.optimizationJobState === 'failed'
    ) {
      return html`
        <div class="optimize-drawer">
          <session-optimization-panel
            .session=${this.session}
            .jobState=${this.optimizationJobState}
          ></session-optimization-panel>
        </div>
      `;
    }
    const messages = this.getReplayMessages();
    const lastIndex = Math.max(messages.length - 1, 0);
    const scopedEvents = this.getOptimizationEvents(messages);
    const hasSuggestions = Boolean(this.optimizationSuggestions?.length);
    // The empty first impression is not only "no suggestions": a short session
    // (e.g. 200 tokens, no tool calls) still yields a fallback suggestion with
    // a zero savings figure, which is the case that actually looks broken. Show
    // the example whenever this session has no savings to report.
    const hasMeaningfulSavings =
      hasSuggestions &&
      (this.optimizationResult?.potential_savings_tokens ?? 0) > 0;
    // The state write lands in a later microtask, so this does not mutate
    // state during this render pass. A real result with no savings now renders
    // the approved no-waste state (3A) instead of the example, so only
    // prefetch the example while this session has produced no result at all.
    if (
      !hasMeaningfulSavings &&
      !this.loadingOptimization &&
      !this.optimizationResult
    ) {
      void this.ensureExampleOptimization();
    }
    const showControls = this.optimizeControlsOpen || !hasSuggestions;
    const selectedModel = this.getSelectedOptimizationModel();
    const selectableModels = this.getSelectableOptimizationModels();
    // The account has models, but every one is a principal-bound OAuth
    // subscription credential that cannot run server-side generation.
    const onlyPrincipalBoundModels =
      !selectableModels.length && this.availableModels.length > 0;
    const optimizationTokenUsage = this.optimizationResult?.token_usage;
    const optimizationCost =
      this.optimizationResult?.estimated_optimization_cost;
    return html`
      <div class="optimize-drawer">
        <div class="event-meta-row">
          <div>
            <div class="event-title">Optimization Suggestions</div>
            <div class="event-meta">
              ${
                hasSuggestions
                  ? html`
                      ${
                        this.optimizationResult?.generated_by === 'model'
                          ? `Generated by ${this.optimizationResult.model_name || selectedModel?.name || 'selected model'}`
                          : 'Showing local suggestions for this session.'
                      }
                      ${
                        optimizationTokenUsage?.total_tokens
                          ? html`
                              ·
                              ${formatNumber(optimizationTokenUsage.total_tokens)}
                              generation tokens
                              ${this.hideCost ? nothing : html` · ${formatCost(optimizationCost)}`}
                            `
                          : nothing
                      }
                    `
                  : onlyPrincipalBoundModels
                    ? html`
                        Your only configured models use a Claude Code or Codex
                        subscription login, which can't run Preloop's own
                        analysis. Add an API key in Settings → AI Models to
                        enable model-generated suggestions. Local suggestions
                        still work.
                      `
                    : html`
                        Analyze this session's token use and get cuts you can
                        verify by replay. Suggestions run on
                        ${selectedModel?.name || 'the account default model'} —
                        generation cost is shown with the results.
                      `
              }
            </div>
          </div>
          ${
            hasSuggestions
              ? html`
                  <div class="replay-dialog-actions">
                    <sl-button
                      size="small"
                      @click=${() =>
                        (this.optimizeControlsOpen =
                          !this.optimizeControlsOpen)}
                    >
                      Regenerate
                    </sl-button>
                  </div>
                `
              : nothing
          }
        </div>
        ${showControls && this.availableModelsLoading ? html`<div role="status">Loading optimization models…</div>` : nothing}
        ${
          showControls && !this.availableModelsLoading
            ? html`
                <div class="optimize-controls">
                  <div class="optimize-control-row">
                    <label>
                      <div class="event-meta">Suggestion model</div>
                      <select
                        class="speed-select-native optimization-model-select"
                        .value=${selectedModel?.id || ''}
                        ?disabled=${
                          !selectableModels.length || this.loadingOptimization
                        }
                        @change=${(event: Event) => {
                          this.optimizeModelId =
                            (event.target as HTMLSelectElement).value || null;
                        }}
                      >
                        ${
                          selectableModels.length
                            ? [...selectableModels]
                                .sort(
                                  (a, b) =>
                                    Number(Boolean(b.is_default)) -
                                    Number(Boolean(a.is_default))
                                )
                                .map(
                                  (model) => html`
                                    <option value=${model.id}>
                                      ${model.name}${
                                        model.is_default ? ' (default)' : ''
                                      }
                                    </option>
                                  `
                                )
                            : onlyPrincipalBoundModels
                              ? html`<option value="">
                                  No API-key model — add one to enable
                                </option>`
                              : html`<option value="">Local fallback</option>`
                        }
                      </select>
                    </label>
                  </div>
                  <div class="optimize-control-row">
                    <div class="optimize-range" style="flex: 1 1 100%;">
                      <div class="event-meta">
                        Optimization scope (events
                        ${this.getEffectiveOptimizeBounds(messages).fromIndex} –
                        ${this.getEffectiveOptimizeBounds(messages).toIndex} of
                        ${formatNumber(Math.max(messages.length, 1))})
                      </div>
                      <div class="optimize-range-dual">
                        <div
                          class="optimize-range-fill"
                          style=${`left: ${
                            lastIndex > 0
                              ? (this.optimizeFromIndex / lastIndex) * 100
                              : 0
                          }%; right: ${
                            lastIndex > 0
                              ? 100 -
                                ((this.optimizeToIndex || lastIndex) /
                                  lastIndex) *
                                  100
                              : 0
                          }%;`}
                        ></div>
                        <input
                          class="timeline-range"
                          type="range"
                          min="0"
                          max=${String(lastIndex)}
                          .value=${String(this.optimizeFromIndex)}
                          aria-label="Optimization scope range start"
                          @input=${(event: Event) => {
                            const value = Number(
                              (event.target as HTMLInputElement).value
                            );
                            this.optimizeFromIndex = Math.min(
                              value,
                              this.optimizeToIndex || lastIndex
                            );
                          }}
                        />
                        <input
                          class="timeline-range"
                          type="range"
                          min="0"
                          max=${String(lastIndex)}
                          .value=${String(this.optimizeToIndex || lastIndex)}
                          aria-label="Optimization scope range end"
                          @input=${(event: Event) => {
                            const value = Number(
                              (event.target as HTMLInputElement).value
                            );
                            this.optimizeToIndex = Math.max(
                              value,
                              this.optimizeFromIndex
                            );
                          }}
                        />
                      </div>
                      ${this.renderOptimizationRangeMarkers(messages)}
                    </div>
                  </div>
                  <div class="source-toggle-row">
                    ${REPLAY_MARKER_LEGEND.map(
                      (item) => html`
                        <button
                          class="legend-item toggle ${
                            this.optimizeSources.has(item.kind) ? '' : 'off'
                          }"
                          type="button"
                          aria-pressed=${this.optimizeSources.has(item.kind)}
                          @click=${() => this.toggleOptimizationSource(item.kind)}
                        >
                          <span class="legend-swatch ${item.kind}"></span>
                          ${item.label}
                        </button>
                      `
                    )}
                  </div>
                  <div class="event-meta">
                    Scope includes ${formatNumber(scopedEvents.length)}
                    event${scopedEvents.length === 1 ? '' : 's'}.
                  </div>
                  <div class="detail-actions">
                    <sl-button
                      size="small"
                      variant="primary"
                      ?loading=${this.loadingOptimization}
                      ?disabled=${
                        this.loadingOptimization || scopedEvents.length === 0
                      }
                      @click=${() => this.requestOptimization(hasSuggestions)}
                    >
                      ${
                        hasSuggestions
                          ? 'Regenerate suggestions'
                          : 'Generate suggestions'
                      }
                    </sl-button>
                  </div>
                </div>
              `
            : nothing
        }
        ${
          hasSuggestions
            ? html`
                <session-optimization-panel
                  .session=${this.session}
                  .events=${scopedEvents.length ? scopedEvents : this.events}
                  .activity=${this.activity}
                  .suggestions=${this.optimizationSuggestions}
                  .optimization=${this.optimizationResult}
                  .appliedActions=${this.optimizationAppliedActions}
                  .applyingSuggestionId=${this.applyingOptimizationSuggestionId}
                  @session-optimization-selected=${(event: CustomEvent) => {
                    this.handleOptimizationSelected(event.detail.suggestion);
                  }}
                ></session-optimization-panel>
              `
            : this.optimizationResult && !this.loadingOptimization
              ? html`
                  <session-optimization-panel
                    .session=${this.session}
                    .optimization=${this.optimizationResult}
                    .suggestions=${this.optimizationSuggestions || []}
                  ></session-optimization-panel>
                `
              : nothing
        }
        ${
          // Shown below whenever this session has produced no result of its
          // own, so the tab still demonstrates what it produces. A result
          // with no savings renders the approved no-waste state instead.
          hasMeaningfulSavings ||
          this.loadingOptimization ||
          this.optimizationResult
            ? nothing
            : this.renderExampleOptimization()
        }
      </div>
    `;
  }

  private renderReplayView() {
    const messages = this.getVisibleReplayMessages();
    if (!messages.length) {
      // A filter can legitimately match nothing; keep a way out instead of a
      // dead-end empty state.
      if (this.transcriptFilterActive) {
        return html`<div class="empty">
          <div>
            No messages match the current filter
            (${this.describeTranscriptFilter()}).
          </div>
          <sl-button size="small" @click=${() => this.clearTranscriptFilter()}>
            <sl-icon name="x-circle" label="Clear filter"></sl-icon>
            Clear filter
          </sl-button>
        </div>`;
      }
      return html`<div class="empty">
        ${this.headerTransport ? 'No messages to replay.' : 'No replayable messages captured for this session.'}
      </div>`;
    }
    return html`
      <div class="replay-dialog-body replay-view">
        <div class="replay-dialog-header">${this.renderReplayControls()}</div>
        <div
          class="replay-scrollport"
          @scroll=${() => this.syncReplayTimeFromScroll()}
          @wheel=${this.markReplayGesture}
          @touchmove=${this.markReplayGesture}
          @mousedown=${this.markReplayGesture}
          @keydown=${this.markReplayGesture}
        >
          <div class="replay-transcript">
            ${this.renderTranscriptHeader()}${this.renderReplaySession()}
          </div>
        </div>
      </div>
    `;
  }

  // Small transcript toolbar rendered above the message list. Hosts the
  // "Failed only" filter toggle (moved out of the playback controls) plus its
  // companion "Clear" affordance. Filtering logic/state is unchanged.
  private renderTranscriptHeader() {
    return html`
      <div class="transcript-header">
        <sl-button
          class="failed-filter-button"
          size="small"
          variant=${
            this.transcriptInspectFilter === 'failed' ? 'danger' : 'default'
          }
          title="Show only failed requests"
          aria-pressed=${this.transcriptInspectFilter === 'failed'}
          @click=${() => this.toggleFailedOnlyFilter()}
        >
          <sl-icon name="exclamation-octagon" label="Failed only"></sl-icon>
          Failed only
        </sl-button>
        ${
          this.transcriptFilterActive
            ? html`<sl-button
                class="clear-filter-button"
                size="small"
                variant="text"
                title=${this.describeTranscriptFilter()}
                @click=${() => this.clearTranscriptFilter()}
              >
                <sl-icon name="x-circle" label="Clear filter"></sl-icon>
                ${this.describeTranscriptFilter()} · Clear
              </sl-button>`
            : nothing
        }
      </div>
    `;
  }

  private getLocalSummary(
    event: FlowGatewayEvent
  ): RuntimeSessionInteractionSummary {
    const userRequest = getGatewayEventUserRequest(event);
    const model =
      event.payload?.model_alias ||
      event.payload?.requested_model ||
      'Model request';
    const endpoint =
      event.payload?.endpoint_kind || event.payload?.endpoint || 'request';
    const outcome = event.payload?.outcome || 'event';
    return {
      event_id: event.id,
      title: `${model} ${outcome}`,
      summary: userRequest
        ? `Captured user request: ${userRequest.slice(0, 360)}`
        : 'No generated summary yet. Generate one to turn the prompt and response into a readable interaction summary.',
      key_points: [
        `${formatNumber(event.payload?.total_tokens as number)} tokens`,
        `${event.payload?.method || 'POST'} ${endpoint}`,
      ],
      risk_level:
        outcome === 'error' || Number(event.payload?.status_code || 0) >= 400
          ? 'high'
          : 'low',
      next_action: null,
      generated_by: 'local',
      model_name: null,
      estimated_summary_cost: 0,
    };
  }

  private renderSummaries() {
    if (!this.events.length) {
      return html`<div class="empty">No model interactions captured.</div>`;
    }
    return html`
      <div class="panel">
        <div class="supporting-note">
          AI summaries are generated on demand with the account default model.
          Use this mode when you want the interaction story first, then expand
          raw prompts only where needed.
        </div>
        ${this.events.map((event) => {
          const summary =
            this.interactionSummaries[event.id] || this.getLocalSummary(event);
          const generated = summary.generated_by === 'model';
          return html`
            <div class="summary-card">
              <div class="event-header">
                <div>
                  <div class="event-title">${summary.title}</div>
                  <div class="event-meta">
                    ${this.formatTime(event.timestamp)} ·
                    ${formatNumber(event.payload?.total_tokens as number)}
                    tokens
                    ${
                      generated && summary.model_name
                        ? html`· summarized by ${summary.model_name}`
                        : ''
                    }
                  </div>
                </div>
                <sl-badge
                  variant=${
                    summary.risk_level === 'high' ? 'danger' : 'neutral'
                  }
                  pill
                >
                  ${generated ? 'AI summary' : 'preview'}
                </sl-badge>
              </div>
              <div class="summary-text">${summary.summary}</div>
              ${
                summary.key_points.length
                  ? html`
                      <ul class="summary-points">
                        ${summary.key_points.map(
                          (point) => html`<li>${point}</li>`
                        )}
                      </ul>
                    `
                  : nothing
              }
              ${
                summary.next_action
                  ? html`<div class="preview">
                      Next: ${summary.next_action}
                    </div>`
                  : nothing
              }
              <div class="detail-actions">
                <sl-button
                  size="small"
                  ?loading=${this.loadingInteractionSummaries.has(event.id)}
                  ?disabled=${generated}
                  @click=${() => this.requestInteractionSummary(event)}
                >
                  ${generated ? 'Summary generated' : 'Generate AI summary'}
                </sl-button>
                <sl-button
                  size="small"
                  @click=${() => this.requestEventDetail(event)}
                >
                  Load full content
                </sl-button>
              </div>
              ${
                this.eventDetails[event.id]
                  ? html`
                      <sl-details>
                        <div slot="summary" class="segment-title">
                          Full captured request messages
                        </div>
                        <div class="message-list">
                          ${this.getRequestMessages(
                            this.eventDetails[event.id]
                          ).map((message) =>
                            this.renderMessage(message, 'chat', message.key)
                          )}
                        </div>
                      </sl-details>
                    `
                  : nothing
              }
            </div>
          `;
        })}
        ${this.renderEventPageSentinel()}
      </div>
    `;
  }

  private getSupportingActivity(): RuntimeSessionActivityItem[] {
    // Browser steps render as their own turns with screenshots.
    // Artifacts render as their own turns too.
    const activity = this.activity.filter(
      (item) => !isBrowserStep(item) && !isArtifactRow(item)
    );
    if (!this.events.length) return activity;
    return activity.filter((item) => {
      if (item.activity_type === 'model_interaction') return false;
      if (item.activity_type === 'model_gateway_call') return false;
      if (this.isToolCallActivity(item)) return false;
      return true;
    });
  }

  private isToolCallActivity(item: RuntimeSessionActivityItem): boolean {
    if (isBrowserStep(item) || isArtifactRow(item)) return false;
    return item.activity_type === 'tool_call' || Boolean(item.tool_name);
  }

  private getToolCallActivity(): RuntimeSessionActivityItem[] {
    return this.activity.filter((item) => this.isToolCallActivity(item));
  }

  private getTranscriptRowCost(row: TranscriptRow): number {
    if (row.kind === 'event') {
      return this.getEventEstimatedCost(row.event) ?? 0;
    }
    return sessionCost(row.item) ?? 0;
  }

  private getTranscriptRows(): TranscriptRow[] {
    const eventRows: TranscriptRow[] = this.events.map((event) => ({
      kind: 'event',
      timestamp: event.timestamp,
      event,
    }));
    const toolRows: TranscriptRow[] = this.getToolCallActivity().map(
      (item) => ({
        kind: 'tool',
        timestamp: item.timestamp || null,
        item,
      })
    );
    let rows: TranscriptRow[];
    switch (this.transcriptFilter) {
      case 'model':
        rows = eventRows;
        break;
      case 'tools':
        rows = toolRows;
        break;
      case 'costly':
        rows = [...eventRows, ...toolRows].filter(
          (row) => this.getTranscriptRowCost(row) > 0
        );
        return rows.sort(
          (left, right) =>
            this.getTranscriptRowCost(right) - this.getTranscriptRowCost(left)
        );
      default:
        rows = [...eventRows, ...toolRows];
    }
    return rows.sort(
      (left, right) =>
        parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime() -
        parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime()
    );
  }

  // --- Unified sortable chat (turn/delta model) -----------------------------

  // The chat-eligible gateway events, merged across sources and de-duplicated by
  // id, sorted oldest-first. This is the natural request order used as the basis
  // for delta computation; sorting for display happens afterwards.
  private getChatEvents(): FlowGatewayEvent[] {
    const merged = this.mergeReplayEvents(
      this.timelineEvents.length ? this.timelineEvents : this.events,
      this.events,
      Object.values(this.eventDetails)
    );
    return merged.filter((event) => {
      // Keep model gateway requests; drop pure non-request markers that carry no
      // conversation. Tool-only events still flow through as tool turns.
      if (event.type.includes('model_gateway')) return true;
      if (event.payload?.tool_name) return true;
      if (getGatewayEventPreviewMessages(event).length) return true;
      return false;
    });
  }

  // A stable signature for a preview message so the same message re-sent across
  // requests collapses to a single delta entry.
  private getMessageSignature(
    message: FlowGatewayConversationPreviewMessage
  ): string {
    const role = (message.role || message.source || 'message').toLowerCase();
    const text = (message.text || '').trim();
    return `${role}::${text}`;
  }

  private messageIsToolRelated(
    message: FlowGatewayConversationPreviewMessage
  ): boolean {
    const role = (message.role || message.source || '').toLowerCase();
    return role.includes('tool') || role.includes('function');
  }

  // Build turns: one per request, each holding only the messages it added
  // relative to the previous request (the growing-prefix delta) plus this
  // request's assistant response.
  /**
   * Idle-TTL expiry annotations keyed by activity/event id, from the latest
   * optimize context profile (measured ApiUsage-backed detector output).
   * Memoized against the current ``optimizationResult`` object identity.
   */
  private getIdleExpiryByEventId(): Map<string, ChatTurnIdleExpiry> {
    if (
      this.idleExpiryByEventIdCache &&
      this.idleExpiryByEventIdCache.source === this.optimizationResult
    ) {
      return this.idleExpiryByEventIdCache.map;
    }
    const byId = new Map<string, ChatTurnIdleExpiry>();
    const events: SessionCacheIdleExpiryEvent[] = Array.isArray(
      this.optimizationResult?.context_profile?.cache_profile
        ?.idle_expiry_events
    )
      ? this.optimizationResult!.context_profile!.cache_profile!
          .idle_expiry_events!
      : [];
    for (const event of events) {
      if (!event || typeof event.event_id !== 'string') continue;
      const idleSeconds = Number(event.idle_seconds ?? 0);
      const rewrittenTokens = Number(event.rewritten_tokens ?? 0);
      const extraRaw = event.measured_extra_cost_usd;
      const extraCostUsd =
        typeof extraRaw === 'number' && Number.isFinite(extraRaw)
          ? extraRaw
          : null;
      byId.set(event.event_id, {
        idleSeconds,
        extraCostUsd,
        rewrittenTokens,
      });
    }
    this.idleExpiryByEventIdCache = {
      source: this.optimizationResult,
      map: byId,
    };
    return byId;
  }

  private formatIdleDuration(seconds: number): string {
    if (!Number.isFinite(seconds) || seconds <= 0) return 'idle';
    if (seconds < 60) return `idle ${Math.round(seconds)}s`;
    const minutes = seconds / 60;
    if (minutes < 60) {
      const rounded =
        minutes >= 10 ? Math.round(minutes) : Number(minutes.toFixed(1));
      return `idle ${rounded}m`;
    }
    const hours = minutes / 60;
    const rounded = hours >= 10 ? Math.round(hours) : Number(hours.toFixed(1));
    return `idle ${rounded}h`;
  }

  // Cache only within one render: detail/activity/optimization changes and
  // imperative copy/jump calls always derive from their current inputs.
  private renderingChat = false;
  private renderedChatTurns: ChatTurn[] | null = null;
  private readonly CHAT_WINDOW_SIZE = 100;
  private chatWindowStart = 0;
  private chatWindowAnchor: string | null = null;
  private chatLatestFocusId: string | null = null;
  private chatFocusToKeep: { id: string; anchor: string } | null = null;

  private getChatTurns(): ChatTurn[] {
    if (this.renderedChatTurns) return this.renderedChatTurns;
    const events = this.getChatEvents();
    const tools = sessionTools(this.toolEvents, this.activity);
    const seenSignatures = new Set<string>();
    const eventTurns: ChatTurn[] = [];
    const idleExpiryById = this.getIdleExpiryByEventId();

    events.forEach((event) => {
      const previewMessages = getGatewayEventPreviewMessages(event);
      const deltaMessages: ChatTurnMessage[] = [];
      let toolCallCount = 0;

      previewMessages.forEach((message, messageIndex) => {
        const text = (message.text || '').trim();
        // Skip empty/metadata noise so turns stay readable.
        if (!text && !message.redacted) return;
        const signature = this.getMessageSignature(message);
        // Delta: only render a message the first time we encounter it across
        // the growing message lists.
        if (text && seenSignatures.has(signature)) return;
        if (text) seenSignatures.add(signature);
        const isToolRelated = this.messageIsToolRelated(message);
        if (
          isToolRelated &&
          message.tool_call_ids?.length &&
          message.tool_call_ids.every((id) =>
            tools.some(
              (tool) => tool.callId === id && tool.result !== undefined
            )
          )
        )
          return;
        if (isToolRelated) toolCallCount += 1;
        deltaMessages.push({
          ...message,
          key: `${event.id}:turn:${messageIndex}`,
          signature,
          isToolRelated,
        });
      });

      eventTurns.push({
        id: event.id,
        index: 0,
        event,
        timestamp: event.timestamp,
        title: this.getEventTitle(event),
        deltaMessages,
        totalTokens: this.getEventTotalTokens(event),
        promptTokens: Number(event.payload?.prompt_tokens || 0),
        completionTokens: Number(event.payload?.completion_tokens || 0),
        cachedTokens: this.getEventCachedTokens(event),
        estimatedCost: this.getEventEstimatedCost(event),
        toolCallCount,
        failed: this.eventIsFailure(event),
        isActivity: false,
        idleExpiry: idleExpiryById.get(event.id) || null,
      });
    });

    // Fold supporting agent-control messages (operator messages, etc.) inline so
    // the talk dialog's live chat keeps showing them in the flow.
    const activityTurns: ChatTurn[] =
      this.getAgentControlActivityMessages().map((message, index) => ({
        id: `activity:${message.timestamp || ''}:${index}`,
        index: 0,
        event: null,
        timestamp: message.timestamp || null,
        // An agent-control activity is an operator/talk message, NOT a gateway
        // request, so it must not be mislabeled "Developer message".
        title: this.getActivityTurnLabel(message),
        deltaMessages: [
          {
            ...message,
            key: `activity:turn:${index}`,
            signature: this.getMessageSignature(message),
            isToolRelated: this.messageIsToolRelated(message),
          },
        ],
        totalTokens: 0,
        promptTokens: 0,
        completionTokens: 0,
        cachedTokens: null,
        estimatedCost: 0,
        toolCallCount: 0,
        failed: false,
        // Suppress the meaningless 0 tok / $0 / 0 tools stats for activity turns.
        isActivity: true,
        noteId: message.noteId || null,
        activityId: message.activityId || null,
        idleExpiry: null,
      }));

    const browserStepTurns: ChatTurn[] = sortBrowserSteps(this.activity).map(
      (item) => ({
        id: browserStepKey(item),
        index: 0,
        event: null,
        timestamp: item.timestamp || null,
        title: item.title || 'Browser step',
        deltaMessages: [],
        totalTokens: 0,
        promptTokens: 0,
        completionTokens: 0,
        cachedTokens: null,
        estimatedCost: 0,
        toolCallCount: 0,
        failed: String(item.status || '').toLowerCase() === 'failed',
        isActivity: true,
        browserStep: item,
        idleExpiry: null,
      })
    );

    const artifactTurns: ChatTurn[] = this.activity
      .filter((item) => isArtifactRow(item) && artifactRowMetadata(item))
      .map((item) => ({
        id: artifactRowKey(artifactRowMetadata(item)!.id),
        index: 0,
        event: null,
        timestamp: item.timestamp || null,
        title: item.title || 'Artifact',
        deltaMessages: [],
        totalTokens: 0,
        promptTokens: 0,
        completionTokens: 0,
        cachedTokens: null,
        estimatedCost: 0,
        toolCallCount: 0,
        failed: false,
        isActivity: true,
        artifact: item,
        idleExpiry: null,
      }));

    const turns = [
      ...eventTurns,
      ...activityTurns,
      ...browserStepTurns,
      ...artifactTurns,
    ].sort(
      (left, right) =>
        parseUTCDate(left.timestamp || '1970-01-01T00:00:00Z').getTime() -
        parseUTCDate(right.timestamp || '1970-01-01T00:00:00Z').getTime()
    );
    // Re-index in natural chat order so sort/filter can reorder in place while
    // preserving a stable oldest-first ordering reference.
    turns.forEach((turn, index) => {
      turn.index = index;
    });
    if (this.renderingChat) this.renderedChatTurns = turns;
    return turns;
  }

  // Message order inside a turn follows the turn sort: with newest-first
  // turns, the latest message of each request also renders first, so the very
  // latest exchange is the first thing on screen. Chronological (oldest) sort
  // keeps natural conversation order.
  private orderMessagesForChatSort<T>(messages: T[]): T[] {
    return this.chatSort === 'newest' ? [...messages].reverse() : messages;
  }

  private turnArtifactGroup(turn: ChatTurn): ArtifactKindGroup | null {
    if (!turn.artifact) return null;
    const meta = artifactRowMetadata(turn.artifact);
    return meta
      ? artifactView(turn.artifact, this.artifacts[meta.id])?.group || null
      : null;
  }

  private turnPassesTypeFilter(turn: ChatTurn): boolean {
    if (this.artifactKindFilter) {
      if (turn.browserStep) {
        return (
          this.artifactKindFilter === 'screenshot' &&
          browserStepHasScreenshot(turn.browserStep)
        );
      }
      return this.turnArtifactGroup(turn) === this.artifactKindFilter;
    }
    if (this.chatTypeFilter === 'all') return true;
    // An artifact is something the session produced; keep it in both views.
    if (turn.artifact) return true;
    // A browser action is tool activity, not a message.
    if (turn.browserStep) return this.chatTypeFilter === 'tools';
    if (this.chatTypeFilter === 'tools') return turn.toolCallCount > 0;
    // messages only: non-tool delta messages present.
    return turn.deltaMessages.some((message) => !message.isToolRelated);
  }

  // Sensible slider ceiling: the costliest/largest turn currently in the
  // thread (in the active unit), with a small floor so the slider is always
  // usable even when every turn is tiny.
  private getChatThresholdMax(turns = this.getChatTurns()): number {
    const requestTurns = turns.filter((turn) => !turn.isActivity);
    if (!requestTurns.length) {
      return this.chatThresholdMode === 'tokens' ? 1000 : 1;
    }
    if (this.chatThresholdMode === 'tokens') {
      const max = Math.max(...requestTurns.map((turn) => turn.totalTokens));
      return Math.max(Math.ceil(max), 100);
    }
    const max = Math.max(
      ...requestTurns.map((turn) => turn.estimatedCost ?? 0)
    );
    return Math.max(Number(max.toFixed(4)), 0.01);
  }

  private turnPassesThreshold(turn: ChatTurn): boolean {
    if (!this.chatThreshold) return true;
    const value =
      this.chatThresholdMode === 'tokens'
        ? turn.totalTokens
        : turn.estimatedCost;
    return value !== null && value >= this.chatThreshold;
  }

  // Apply filters then sort in place. Oldest-first is natural chat order.
  private getVisibleChatTurns(): ChatTurn[] {
    const turns = this.getChatTurns().filter(
      (turn) =>
        this.turnPassesTypeFilter(turn) && this.turnPassesThreshold(turn)
    );
    const sorted = [...turns];
    switch (this.chatSort) {
      case 'newest':
        sorted.sort((left, right) => right.index - left.index);
        break;
      case 'costliest':
        sorted.sort(
          (left, right) =>
            (right.estimatedCost ?? -1) - (left.estimatedCost ?? -1)
        );
        break;
      case 'cheapest':
        sorted.sort(
          (left, right) =>
            (left.estimatedCost ?? Infinity) - (right.estimatedCost ?? Infinity)
        );
        break;
      case 'type':
        sorted.sort((left, right) => {
          const leftType = left.toolCallCount > 0 ? 1 : 0;
          const rightType = right.toolCallCount > 0 ? 1 : 0;
          if (leftType !== rightType) return leftType - rightType;
          return left.index - right.index;
        });
        break;
      case 'oldest':
      default:
        sorted.sort((left, right) => left.index - right.index);
        break;
    }
    return sorted;
  }

  // Whole-session cost picture, aggregated from the same per-turn data the chat
  // already computes. Only request turns (gateway calls) carry real
  // tokens/cost/tools; activity turns are excluded from the numeric totals but
  // do not affect the request/outcome counts either.
  private getChatSummary(): {
    totalCost: number | null;
    totalTokens: number;
    promptTokens: number;
    cachedTokens: number;
    cachedPct: number | null;
    toolCallCount: number;
    requestCount: number;
    okCount: number;
    failedCount: number;
  } {
    const requestTurns = this.getChatTurns().filter((turn) => !turn.isActivity);
    let totalCost: number | null = 0;
    let totalTokens = 0;
    let promptTokens = 0;
    let cachedTokens = 0;
    let toolCallCount = 0;
    let okCount = 0;
    let failedCount = 0;
    for (const turn of requestTurns) {
      totalCost =
        totalCost === null || turn.estimatedCost === null
          ? null
          : totalCost + turn.estimatedCost;
      totalTokens += turn.totalTokens;
      promptTokens += turn.promptTokens;
      cachedTokens += turn.cachedTokens ?? 0;
      if (turn.failed) failedCount += 1;
      else okCount += 1;
    }
    // Some providers report prompt tokens without cache reads, others with
    // them. The share is cached over all prompt tokens either way, so it can
    // never exceed 100%.
    const promptWithCache =
      cachedTokens > promptTokens ? promptTokens + cachedTokens : promptTokens;
    const cachedPct =
      promptWithCache > 0
        ? Math.round((cachedTokens / promptWithCache) * 100)
        : null;
    // Count tools the way the Conversation shows them: one row per call.
    toolCallCount = countToolRows(
      sessionTools(this.toolEvents, this.activity).map((tool) => ({
        type: 'tool' as const,
        key: tool.id,
        tool,
      })),
      { activity: this.activity }
    );
    return {
      totalCost,
      totalTokens:
        this.sessionTotalTokens !== null && this.sessionTotalTokens > 0
          ? this.sessionTotalTokens
          : totalTokens,
      promptTokens,
      cachedTokens,
      cachedPct,
      toolCallCount,
      requestCount: requestTurns.length,
      okCount,
      failedCount,
    };
  }

  // The single highest-cost request turn, used to mark the cost story without
  // forcing the user to sort. Only meaningful when there is real spend (>$0) and
  // more than one request turn to compare.
  private getMostExpensiveTurnId(): string | null {
    const requestTurns = this.getChatTurns().filter((turn) => !turn.isActivity);
    if (requestTurns.length < 2) return null;
    let topTurn: ChatTurn | null = null;
    for (const turn of requestTurns) {
      if (
        turn.estimatedCost !== null &&
        turn.estimatedCost > (topTurn?.estimatedCost ?? 0)
      ) {
        topTurn = turn;
      }
    }
    return topTurn?.id ?? null;
  }

  private prefersReducedMotion(): boolean {
    try {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch {
      return false;
    }
  }

  // Scroll a turn into view and flash it. Direct DOM class manipulation (not
  // reactive state) because the highlight is transient eye-candy — routing it
  // through Lit state would force a full re-render just to fade an outline.
  private jumpHighlightTimer: number | null = null;

  // The focus id already honoured, so a re-render does not re-scroll a reader
  // who has since scrolled somewhere else.
  private jumpedFocusEventId: string | null = null;
  /** The note last jumped to, latched apart from the events search. */
  private jumpedNoteFocusId: string | null = null;

  // Auto-page requests issued while hunting for a deep linked turn. Reset
  // when the focus id changes. Bounded so a miss cannot walk a huge session.
  private focusJumpPageRequests = 0;
  private focusJumpTarget: string | null = null;
  private focusJumpRequestedForCount: number | null = null;

  /**
   * Resolve the deep linked turn and jump to it once.
   *
   * The search corpus names a gateway turn by its api usage id and a tool
   * call or transcript message by the activity row id, which is also the
   * gateway event id. Both are accepted; the payload's api usage id is the
   * bridge for model calls.
   *
   * The transcript holds one page at a time. A match past the first page is
   * not in `events` yet, so this asks the observer for further pages until
   * the turn appears, the session is exhausted, or the page bound is hit.
   */
  private eventMatchesFocus(event: FlowGatewayEvent, focusId: string): boolean {
    if (event.id === focusId) return true;
    const payload = event.payload || {};
    if (payload.api_usage_id === focusId) return true;
    const activityId = payload.activity_id;
    if (typeof activityId === 'string' && activityId === focusId) return true;
    const noteId = payload.operator_note_id;
    return typeof noteId === 'string' && noteId === focusId;
  }

  private jumpToFocusedTurn(): void {
    const focusId = this.focusEventId;
    if (!focusId) {
      this.jumpedFocusEventId = null;
      this.jumpedNoteFocusId = null;
      this.focusJumpTarget = null;
      this.focusJumpPageRequests = 0;
      this.focusJumpRequestedForCount = null;
      return;
    }
    if (this.focusJumpTarget !== focusId) {
      this.focusJumpTarget = focusId;
      // Back to a note linked before (A, then B, then A again) lands again.
      this.jumpedNoteFocusId = null;
      this.focusJumpPageRequests = 0;
      this.focusJumpRequestedForCount = null;
    }
    // A delivered note is a timeline row with no gateway twin: it is found
    // in the activity, which arrives whole, so no paging is needed. It is
    // checked before the latch below, because a note linked in a loaded
    // session arrives with a later activity read, after the events search
    // may already have given it up as missing.
    if (this.activity.some((item) => activityNoteId(item) === focusId)) {
      if (this.jumpedNoteFocusId === focusId) return;
      this.jumpedNoteFocusId = focusId;
      this.jumpedFocusEventId = focusId;
      this.revealChatRow((row) => row.turn?.noteId === focusId);
      void this.updateComplete.then(() =>
        this.jumpToTurnElement(
          `.chat-turn[data-note-id="${CSS.escape(focusId)}"]`
        )
      );
      return;
    }
    if (this.jumpedFocusEventId === focusId) return;
    const activity = this.activity.find((item) => item.activity_id === focusId);
    if (activity) {
      this.revealChatRow(
        (row) =>
          row.turn?.activityId === focusId ||
          Boolean(
            row.tool &&
            recordingToolActivity(
              row.tool.id,
              row.tool.callId ?? null,
              this.activity
            ) === focusId
          )
      );
      void this.updateComplete.then(() => {
        const target = this.renderRoot.querySelector(
          `[data-activity-id="${CSS.escape(focusId)}"], [data-recording-activity="${CSS.escape(focusId)}"]`
        );
        if (!target) return;
        this.jumpedFocusEventId = focusId;
        target.scrollIntoView({ block: 'start', behavior: 'instant' });
        target.classList.add('jump-highlight');
        if (this.jumpHighlightTimer !== null)
          window.clearTimeout(this.jumpHighlightTimer);
        this.jumpHighlightTimer = window.setTimeout(
          () => target.classList.remove('jump-highlight'),
          2000
        );
      });
      return;
    }
    const events = this.events || [];
    const match = events.find((event) =>
      this.eventMatchesFocus(event, focusId)
    );
    if (match) {
      this.jumpedFocusEventId = focusId;
      // After the turns for these events have painted.
      void this.updateComplete.then(() => this.jumpToTurn(match.id));
      return;
    }
    // An empty list is "not loaded yet".
    if (events.length === 0) {
      return;
    }
    if (
      this.hasMoreEvents &&
      this.focusJumpPageRequests < FOCUS_JUMP_MAX_PAGES
    ) {
      if (
        !this.loadingMoreEvents &&
        this.focusJumpRequestedForCount !== events.length
      ) {
        this.focusJumpRequestedForCount = events.length;
        this.focusJumpPageRequests += 1;
        this.requestMoreEvents();
      }
      return;
    }
    // Either the session is fully loaded or the page bound was hit. Latch
    // so later re-renders do not keep looking. Request a follow-up update
    // so the missing-turn hint can render without writing state mid-update.
    this.jumpedFocusEventId = focusId;
    void this.updateComplete.then(() => this.requestUpdate());
  }

  private currentFocusJumpHint(): 'paging' | 'keep-paging' | 'missing' | null {
    const focusId = this.focusEventId;
    if (!focusId) return null;
    if (this.activity.some((item) => activityNoteId(item) === focusId)) {
      return null;
    }
    const events = this.events || [];
    const match = events.find((event) =>
      this.eventMatchesFocus(event, focusId)
    );
    if (match) return null;
    if (this.jumpedFocusEventId === focusId) {
      return this.hasMoreEvents ? 'keep-paging' : 'missing';
    }
    if (events.length > 0 && this.hasMoreEvents) return 'paging';
    return null;
  }

  private renderFocusJumpHint() {
    const hint = this.currentFocusJumpHint();
    if (!hint) return nothing;
    const text =
      hint === 'paging'
        ? 'Loading earlier turns to reach this match.'
        : hint === 'keep-paging'
          ? 'This match is on a turn not yet loaded. Keep paging to reach it.'
          : 'This match is not in the loaded transcript.';
    return html`
      <div class="focus-jump-hint" data-testid="focus-jump-hint">${text}</div>
    `;
  }

  private jumpToTurn(eventId: string): void {
    this.revealChatRow((row) => row.turn?.event?.id === eventId);
    void this.updateComplete.then(() =>
      this.jumpToTurnElement(
        `.chat-turn[data-event-id="${CSS.escape(eventId)}"]`
      )
    );
  }

  private jumpToTurnElement(selector: string): void {
    const turn = this.shadowRoot?.querySelector(selector) as HTMLElement | null;
    if (!turn) return;
    turn.scrollIntoView({
      behavior: this.prefersReducedMotion() ? 'auto' : 'smooth',
      block: 'center',
    });
    // One highlight at a time: a second jump moves the flash to its new
    // target instead of leaving two turns glowing.
    if (this.jumpHighlightTimer !== null) {
      window.clearTimeout(this.jumpHighlightTimer);
      this.shadowRoot
        ?.querySelectorAll('.chat-turn.jump-highlight')
        .forEach((el) => el.classList.remove('jump-highlight'));
    }
    turn.classList.add('jump-highlight');
    this.jumpHighlightTimer = window.setTimeout(() => {
      this.jumpHighlightTimer = null;
      turn.classList.remove('jump-highlight');
    }, 1600);
  }

  // First failed request turn in the order the user currently sees, so the
  // jump lands on the failure nearest the top of the visible thread.
  private getFirstFailedVisibleEventId(): string | null {
    const failed = this.getVisibleChatTurns().find(
      (turn) => turn.failed && turn.event
    );
    return failed?.event?.id ?? null;
  }

  // Vim-style keyboard navigation over the chat thread, delegated from the
  // .chat-thread container so per-turn listeners are unnecessary. Only fires
  // when focus is already inside the thread — page-level keys stay untouched.
  private handleChatThreadKeydown(event: KeyboardEvent): void {
    // Never steal keystrokes from interactive controls inside turns
    // (expand buttons, selects, threshold inputs, etc.).
    const origin = event.composedPath()[0] as HTMLElement | undefined;
    const originTag = origin?.tagName?.toLowerCase() || '';
    if (
      ['input', 'select', 'textarea', 'button', 'sl-button'].includes(originTag)
    ) {
      return;
    }
    const active = this.shadowRoot?.activeElement as HTMLElement | null;
    const focusedTurn = active?.closest('.chat-turn') as HTMLElement | null;
    if (!focusedTurn) return;
    const rowId =
      focusedTurn.closest<HTMLElement>('[data-chat-row-id]')?.dataset.chatRowId;
    const turns = this.chatRows.shown.filter((row) => row.turn);
    const index = turns.findIndex((row) => row.id === rowId);
    if (index === -1) return;
    const focusRow = (target: ChatRow | undefined) => {
      if (!target) return;
      this.revealChatRow((row) => row.id === target.id);
      const focus = () =>
        this.renderRoot
          .querySelector<HTMLElement>(
            `[data-chat-row-id="${CSS.escape(target.id)}"] .chat-turn`
          )
          ?.focus();
      if (this.isUpdatePending) void this.updateComplete.then(focus);
      else focus();
    };
    switch (event.key) {
      case 'j':
      case 'ArrowDown':
        focusRow(turns[Math.min(index + 1, turns.length - 1)]);
        break;
      case 'k':
      case 'ArrowUp':
        focusRow(turns[Math.max(index - 1, 0)]);
        break;
      case 'Home':
        focusRow(turns[0]);
        break;
      case 'End':
        focusRow(turns[turns.length - 1]);
        break;
      case 'Enter':
      case 'o': {
        const eventId = focusedTurn.dataset.eventId;
        if (eventId) this.toggleTurnExpanded(eventId);
        break;
      }
      default:
        return;
    }
    event.preventDefault();
  }

  private toggleTurnExpanded(eventId: string): void {
    const next = new Set(this.expandedTurnEventIds);
    if (next.has(eventId)) {
      next.delete(eventId);
    } else {
      next.add(eventId);
      // Lazy-load the full payload only when expanded.
      const event = this.getReplayEventById(eventId);
      if (event && !this.eventDetails[eventId]) {
        this.requestEventDetail(event);
      }
    }
    this.expandedTurnEventIds = next;
  }

  private getChatRoleKind(
    message: FlowGatewayConversationPreviewMessage
  ): ReplayMarkerKind {
    const role = (message.role || message.source || 'message').toLowerCase();
    if (role.includes('tool') || role.includes('function')) return 'tool';
    if (role.includes('system')) return 'system';
    if (role.includes('developer')) return 'developer';
    if (role.includes('assistant') || role.includes('agent')) return 'agent';
    return 'user';
  }

  private renderChatBubble(message: ChatTurnMessage) {
    const kind = this.getChatRoleKind(message);
    const role = message.role || message.source || 'message';
    const bubbleRole =
      kind === 'agent'
        ? 'assistant'
        : kind === 'tool'
          ? 'tool'
          : kind === 'user'
            ? 'user'
            : kind;
    const fullText = this.normalizeMessageText(message);
    const displayText = fullText
      ? fullText
      : message.redacted
        ? 'Content redacted by capture policy.'
        : 'No text content captured.';
    const isLong = displayText.length > 1800;
    // Per-message expand state, keyed by this bubble's stable unique key. Each
    // message toggles independently — read and write the SAME key so the right
    // bubble (and only it) expands/collapses.
    const isExpanded = this.expandedMessageKeys.has(message.key);
    const text =
      isLong && !isExpanded ? `${displayText.slice(0, 1800)}...` : displayText;
    return html`
      <div class="chat-message ${bubbleRole}">
        <div class="message-role">
          ${role}
          ${
            message.truncated || hasTruncationMarker(fullText)
              ? html`<sl-badge variant="warning" pill>Truncated</sl-badge>`
              : nothing
          }
          ${
            message.redacted
              ? html`<sl-badge variant="warning" pill>Redacted</sl-badge>`
              : nothing
          }
        </div>
        ${this.renderMessageText(text, message)}
        ${
          isLong
            ? html`
                <div class="detail-actions">
                  <sl-button
                    size="small"
                    @click=${() => this.toggleMessage(message.key)}
                  >
                    ${isExpanded ? 'Collapse message' : 'Show full message'}
                  </sl-button>
                </div>
              `
            : nothing
        }
      </div>
    `;
  }

  // Compact, secondary-weight cached-tokens annotation (e.g. "14.2k cached")
  // so prompt-cache savings are visible without dominating the header.
  private formatCachedTokens(cached: number): string {
    if (cached >= 1000) {
      return `${(cached / 1000).toFixed(1).replace(/\.0$/, '')}k cached`;
    }
    return `${formatNumber(cached)} cached`;
  }

  private renderChatTurnHeader(turn: ChatTurn, isMostExpensive = false) {
    const idle = turn.idleExpiry;
    const idleCostLabel = this.hideCost
      ? 'cache expired'
      : idle && idle.extraCostUsd != null && idle.extraCostUsd > 0
        ? `this turn cost ${formatCost(idle.extraCostUsd)} extra`
        : 'cache expired (write premium unpriced)';
    return html`
      <div class="chat-turn-header">
        <div class="chat-turn-header-main">
          <span class="chat-turn-title">${turn.title}</span>
          ${
            isMostExpensive
              ? html`<span
                  class="chat-turn-cost-chip"
                  title="Highest-cost request in this session"
                >
                  <sl-icon name="exclamation-triangle"></sl-icon>
                  Most expensive
                </span>`
              : nothing
          }
          <span
            class="chat-turn-time"
            title=${this.formatDateTime(turn.timestamp)}
            >${this.formatRelativeTime(turn.timestamp)}</span
          >
        </div>
        <div class="chat-turn-badges">
          ${
            turn.isActivity
              ? nothing
              : html`
                  <span class="chat-turn-stat">
                    ${formatNumber(turn.totalTokens)}
                    tok${
                      turn.cachedTokens
                        ? html` (${this.formatCachedTokens(turn.cachedTokens)})`
                        : nothing
                    }
                  </span>
                  ${
                    this.hideCost
                      ? nothing
                      : html`<span class="chat-turn-stat"
                          >${formatCost(turn.estimatedCost)}</span
                        >`
                  }
                  <span
                    class="chat-turn-stat ${
                      turn.toolCallCount ? 'has-tools' : ''
                    }"
                  >
                    ${formatNumber(turn.toolCallCount)}
                    tool${turn.toolCallCount === 1 ? '' : 's'}
                  </span>
                `
          }
          ${
            turn.failed
              ? html`<sl-badge variant="danger" pill>failed</sl-badge>`
              : nothing
          }
        </div>
      </div>
      ${
        idle
          ? html`
              <div
                class="chat-turn-idle-expiry"
                data-testid="idle-cache-expiry"
                title="Measured idle TTL cache expiry on a stable prefix"
              >
                <sl-icon name="hourglass-split"></sl-icon>
                <span>
                  ${this.formatIdleDuration(idle.idleSeconds)}, cache expired,
                  ${idleCostLabel}
                  ${
                    idle.rewrittenTokens > 0
                      ? html` · ${formatNumber(idle.rewrittenTokens)} tokens
                        re-written`
                      : nothing
                  }
                </span>
              </div>
            `
          : nothing
      }
    `;
  }

  // Drill-down: full request context for an expanded turn. Uses the lazy
  // eventDetails fetch: the complete message list, model, tokens, finish
  // reason, retries, and tools with per-tool schema cost. It does not open
  // a further tree per message or per tool.
  private renderChatTurnDetail(turn: ChatTurn) {
    if (!turn.event) return nothing;
    const detail = this.eventDetails[turn.event.id];
    if (!detail) {
      const eventId = turn.event.id;
      return html`
        <div class="chat-turn-detail">
          <div class="replay-detail-placeholder" data-event-id=${eventId}>
            <sl-spinner></sl-spinner>
            <span class="event-meta">Loading full request context…</span>
          </div>
        </div>
      `;
    }
    const fullMessages = this.getRequestMessages(detail);
    const payload = detail.payload || {};
    const cachedTokens = this.getEventCachedTokens(detail);
    // Split the full context into the re-sent prefix (messages this turn did
    // NOT add — the part the provider serves from prompt cache on agentic
    // loops) and the fresh tail. The prefix is collapsed by default: it
    // repeats content already shown in earlier turns and, on long sessions,
    // buries the one new exchange the operator expanded the turn to see.
    const turnSignatures = new Set(
      turn.deltaMessages.map((message) => message.signature)
    );
    let prefixEnd = 0;
    while (
      prefixEnd < fullMessages.length &&
      !turnSignatures.has(this.getMessageSignature(fullMessages[prefixEnd]))
    ) {
      prefixEnd += 1;
    }
    // The turn has delta messages but NONE matched the raw request payload
    // (e.g. preview truncation/redaction changed the text). A confident split
    // is impossible — show everything rather than mislabel the whole request
    // as re-sent context.
    if (turnSignatures.size > 0 && prefixEnd >= fullMessages.length) {
      prefixEnd = 0;
    }
    const cachedPrefix = fullMessages.slice(0, prefixEnd);
    const freshMessages = this.orderMessagesForChatSort(
      fullMessages.slice(prefixEnd)
    );
    const tools = Array.isArray(
      (payload.request as Record<string, unknown>)?.tools
    )
      ? ((payload.request as Record<string, unknown>).tools as unknown[])
      : [];
    return html`
      <div class="chat-turn-detail">
        ${payload.upstream_provider || payload.upstream_request_id ? html`<div class="event-meta">Served by: ${payload.upstream_provider || 'Not reported'} · Generation: ${payload.upstream_request_id || 'Not reported'}</div>` : nothing}
        ${payload.upstream_parameters ? html`<sl-details summary="Effective upstream request"><pre>${JSON.stringify(payload.upstream_parameters, null, 2)}</pre></sl-details>` : nothing}
        <div class="event-meta">
          Model: ${payload.model_alias || payload.requested_model || 'n/a'} ·
          Prompt ${formatNumber(Number(payload.prompt_tokens || 0))} ·
          Completion ${formatNumber(Number(payload.completion_tokens || 0))}
          ${
            cachedTokens
              ? html`· Cached ${formatNumber(cachedTokens)}`
              : nothing
          }
          · Finish: ${payload.finish_reason || 'n/a'}
          ${
            payload.is_retry || Number(payload.gateway_attempt || 1) > 1
              ? html`· retry #${Number(payload.gateway_attempt || 1)}`
              : nothing
          }
        </div>
        <sl-details>
          <div slot="summary" class="segment-title">
            Full request context (${fullMessages.length}
            message${fullMessages.length === 1 ? '' : 's'})
          </div>
          <div class="message-list">
            ${
              cachedPrefix.length
                ? html`
                    <sl-details class="cached-prefix-details">
                      <div slot="summary" class="event-meta">
                        ${cachedPrefix.length} earlier context
                        message${cachedPrefix.length === 1 ? '' : 's'} re-sent
                        from previous
                        turns${
                          cachedTokens
                            ? ` (~${formatNumber(cachedTokens)} tok prompt-cached)`
                            : ''
                        }
                        — expand to view
                      </div>
                      ${cachedPrefix.map((message) =>
                        this.renderMessage(message, 'chat', message.key)
                      )}
                    </sl-details>
                  `
                : nothing
            }
            ${
              freshMessages.length
                ? freshMessages.map((message) =>
                    this.renderMessage(message, 'chat', message.key)
                  )
                : cachedPrefix.length
                  ? nothing
                  : html`<div class="event-meta">
                      No request messages captured for this event.
                    </div>`
            }
          </div>
        </sl-details>
        ${
          tools.length
            ? html`
                <sl-details>
                  <div slot="summary" class="segment-title">
                    Tools carried (${tools.length})
                  </div>
                  <div class="message-list">
                    ${tools.map((tool) => {
                      const record = (tool || {}) as Record<string, unknown>;
                      const fn = (record.function || record) as Record<
                        string,
                        unknown
                      >;
                      const name = String(fn.name || record.name || 'tool');
                      const schemaTokens = Math.ceil(
                        JSON.stringify(tool).length / 4
                      );
                      return html`
                        <div class="tool-row">
                          <div class="tool-row-main">
                            <sl-icon name="wrench-adjustable"></sl-icon>
                            <span class="tool-row-name">${name}</span>
                          </div>
                          <div class="tool-row-chips">
                            <span class="metric-pill"
                              >~${formatNumber(schemaTokens)} schema tok</span
                            >
                          </div>
                        </div>
                      `;
                    })}
                  </div>
                </sl-details>
              `
            : nothing
        }
        ${
          this.rawPayloads
            ? html`
                <div class="raw-event-container">
                  ${this.renderRawGatewayEvent(detail)}
                </div>
              `
            : nothing
        }
      </div>
    `;
  }

  private scrollToChatRow(
    selector: string,
    matches: (row: ChatRow) => boolean,
    focus = true
  ): boolean {
    const scroll = () => {
      const row = this.renderRoot.querySelector<HTMLElement>(selector);
      row?.scrollIntoView({
        behavior: 'smooth',
        block: focus ? 'center' : 'nearest',
      });
      if (focus) row?.focus({ preventScroll: true });
    };
    if (this.renderRoot.querySelector(selector)) {
      scroll();
      return true;
    }
    if (!this.revealChatRow(matches)) return false;
    void this.updateComplete.then(scroll);
    return true;
  }

  /** Scroll the turn of one browser step into view and focus it. */
  scrollToBrowserStep(key: string): boolean {
    return this.scrollToChatRow(
      `[data-browser-step-key="${CSS.escape(key)}"]`,
      (row) => Boolean(row.turn?.browserStep) && row.id === key
    );
  }

  /** Scroll the turn of one artifact into view and focus its row. */
  scrollToArtifact(artifactId: string): boolean {
    const key = artifactRowKey(artifactId);
    return this.scrollToChatRow(
      `[data-artifact-key="${CSS.escape(key)}"] session-artifact-row`,
      (row) => Boolean(row.turn?.artifact) && row.id === key
    );
  }

  /** The observer calls this only while recording-follow is not paused. */
  scrollToRecordingActivity(activityId: string): boolean {
    return this.scrollToChatRow(
      `[data-recording-activity="${CSS.escape(activityId)}"]`,
      (row) =>
        (row.tool
          ? recordingToolActivity(
              row.tool.id,
              row.tool.callId ?? null,
              this.activity
            )
          : (row.turn?.browserStep?.activity_id ??
            recordingEventActivity(
              row.turn?.event ?? null,
              this.recordingSync
            ))) === activityId,
      false
    );
  }

  private renderArtifactTurn(turn: ChatTurn) {
    const item = turn.artifact!;
    const meta = artifactRowMetadata(item);
    const view = meta ? artifactView(item, this.artifacts[meta.id]) : null;
    if (!meta || !view) return nothing;
    const parent = view.parentArtifactId
      ? this.artifacts[view.parentArtifactId]
      : null;
    return html`<div
      class="chat-turn browser-step-turn artifact-turn"
      data-artifact-key=${turn.id}
    >
      <session-artifact-row
        .syncedRecordingPlayer=${this.syncedRecordingPlayer}
        .item=${item}
        .artifact=${view}
        .sessionId=${this.session?.id || ''}
        .parentName=${parent?.name || ''}
        ?highlighted=${this.highlightArtifactId === meta.id}
      ></session-artifact-row>
    </div>`;
  }

  private renderToolRow(tool: SessionTool) {
    const recordingId = recordingToolActivity(
      tool.id,
      tool.callId ?? null,
      this.activity
    );
    return html`<div
      class=${
        recordingId && recordingId === this.recordingActivityId
          ? 'recording-current'
          : ''
      }
      data-recording-activity=${recordingId ?? nothing}
    >
      ${recordingCue(this, recordingId, this.recordingSync, this.recordingEnabled)}<session-tool-card
        .tool=${tool}
      ></session-tool-card>
    </div>`;
  }

  /** Only the agent's own words are Markdown; the rest shows as sent. */
  private renderMessageText(
    text: string,
    message: FlowGatewayConversationPreviewMessage
  ) {
    return this.getChatRoleKind(message) === 'agent'
      ? agentText(text, 'message-text')
      : html`<div class="message-text">${text}</div>`;
  }

  private renderChatTurn(
    turn: ChatTurn,
    mostExpensiveTurnId: string | null = null
  ) {
    if (turn.artifact) return this.renderArtifactTurn(turn);
    if (turn.browserStep) {
      return html`<div
        class="chat-turn browser-step-turn ${turn.browserStep.activity_id === this.recordingActivityId ? 'recording-current' : ''}"
        data-recording-activity=${turn.browserStep.activity_id ?? nothing}
        tabindex="0"
        data-browser-step-key=${turn.id}
      >
        ${recordingCue(this, turn.browserStep.activity_id, this.recordingSync, this.recordingEnabled)}
        <browser-step-row
          .item=${turn.browserStep}
          .sessionId=${this.session?.id || ''}
        ></browser-step-row>
      </div>`;
    }
    const event = turn.event;
    const isMostExpensive = Boolean(
      mostExpensiveTurnId && turn.id === mostExpensiveTurnId
    );
    const expanded = event ? this.expandedTurnEventIds.has(event.id) : false;
    // Lazy AI-summary support: mark turns whose events warrant a summary so the
    // summary IntersectionObserver can request one, and swap bubbles for the
    // summary when one is available and summarisation is enabled.
    const needsSummary = Boolean(event && this.eventNeedsSummary(event));
    const summary =
      event && needsSummary ? this.interactionSummaries[event.id] : null;
    const showSummary =
      this.summarizeVisibleContent &&
      summary &&
      Boolean(event) &&
      !this.fullTextEventIds.has(event?.id || '');
    const recordingId = recordingEventActivity(event, this.recordingSync);
    return html`
      <div
        class="chat-turn ${turn.failed ? 'failed' : ''} ${
          isMostExpensive ? 'most-expensive' : ''
        } ${needsSummary ? 'summary-candidate' : ''} ${
          recordingId && recordingId === this.recordingActivityId
            ? 'recording-current'
            : ''
        }"
        data-event-id=${event ? event.id : nothing}
        data-note-id=${turn.noteId || nothing}
        data-activity-id=${turn.activityId || nothing}
        data-recording-activity=${recordingId ?? nothing}
        tabindex="0"
      >
        ${this.renderChatTurnHeader(turn, isMostExpensive)}
        ${recordingCue(this, recordingId, this.recordingSync, this.recordingEnabled)}
        ${
          showSummary && summary
            ? html`
                <div class="summary-card">
                  <div class="summary-text">${summary.summary}</div>
                  ${
                    summary.key_points.length
                      ? html`
                          <ul class="summary-points">
                            ${summary.key_points.map(
                              (point) => html`<li>${point}</li>`
                            )}
                          </ul>
                        `
                      : nothing
                  }
                  <div class="detail-actions">
                    <sl-button
                      size="small"
                      @click=${() => event && this.toggleEventFullText(event.id)}
                    >
                      Show full text
                    </sl-button>
                  </div>
                </div>
              `
            : html`
                <div class="chat-turn-bubbles">
                  ${
                    turn.deltaMessages.length
                      ? repeat(
                          this.orderMessagesForChatSort(turn.deltaMessages),
                          (message) => message.key,
                          (message) => this.renderChatBubble(message)
                        )
                      : html`<div class="chat-turn-empty">
                          No new messages in this turn (resent context only).
                        </div>`
                  }
                </div>
              `
        }
        ${
          event
            ? html`
                <div class="detail-actions">
                  <sl-button
                    size="small"
                    ?loading=${this.loadingEventDetails.has(event.id)}
                    @click=${() => this.toggleTurnExpanded(event.id)}
                  >
                    ${expanded ? 'Hide full context' : 'Expand full context'}
                  </sl-button>
                </div>
                ${expanded ? this.renderChatTurnDetail(turn) : nothing}
              `
            : nothing
        }
      </div>
    `;
  }

  // Clamp + store the "hide below" threshold. Shared by the number input and
  // the slider so the two stay in sync (and never exceed the slider ceiling).
  private setChatThreshold(value: number): void {
    if (!Number.isFinite(value) || value <= 0) {
      this.chatThreshold = 0;
      return;
    }
    this.chatThreshold = Math.min(value, this.getChatThresholdMax());
  }

  // Whole-session cost picture at a glance: a quiet dashboard line at the top of
  // the chat. Renders in both the talk dialog and the observer (shared
  // component). Suppressed when there are no request turns to summarise.
  private renderChatSummaryBar() {
    const summary = this.getChatSummary();
    if (!summary.requestCount) return nothing;
    // Stats double as navigation when there is a turn worth jumping to: Cost
    // links to the most-expensive turn, Outcome to the first visible failure.
    // Buttons (not spans with click handlers) keep them keyboard accessible.
    const mostExpensiveTurnId = this.getMostExpensiveTurnId();
    const firstFailedEventId = summary.failedCount
      ? this.getFirstFailedVisibleEventId()
      : null;
    return html`
      <div
        class="chat-summary-bar"
        role="group"
        aria-label="Session cost summary"
      >
        ${
          this.hideCost || this.headerTransport
            ? nothing
            : mostExpensiveTurnId
              ? html`<button
                  class="chat-summary-item chat-summary-link"
                  title="Jump to most expensive turn"
                  @click=${() => this.jumpToTurn(mostExpensiveTurnId)}
                >
                  <span class="chat-summary-label">Cost</span>
                  <span class="chat-summary-value"
                    >${formatCost(summary.totalCost)}</span
                  >
                </button>`
              : html`<span class="chat-summary-item">
                  <span class="chat-summary-label">Cost</span>
                  <span class="chat-summary-value"
                    >${formatCost(summary.totalCost)}</span
                  >
                </span>`
        }
        <span class="chat-summary-item">
          <span
            class="chat-summary-label"
            title="Same total as the session header. Cached prompt tokens are part of it and billed at the cache-read price."
            >Tokens</span
          >
          <span class="chat-summary-value"
            >${formatNumber(summary.totalTokens)}</span
          >
          ${
            summary.cachedTokens > 0
              ? html`<span
                  class="chat-summary-sub"
                  data-testid="chat-summary-cached"
                  title="Cache reads divided by all prompt tokens: cache reads, cache writes and uncached input. The request log's cache hit ratio leaves cache writes out, so it reads higher."
                  >(${formatNumber(summary.cachedTokens)}
                  cached${
                    summary.cachedPct !== null
                      ? html` · ${summary.cachedPct}% of prompt`
                      : nothing
                  })</span
                >`
              : nothing
          }
        </span>
        <span class="chat-summary-item">
          <span class="chat-summary-label">Tools</span>
          <span
            class="chat-summary-value ${
              summary.toolCallCount ? 'has-tools' : ''
            }"
            >${formatNumber(summary.toolCallCount)}</span
          >
        </span>
        <span class="chat-summary-item">
          <span class="chat-summary-label">Requests</span>
          <span class="chat-summary-value"
            >${formatNumber(summary.requestCount)}</span
          >
        </span>
        ${
          firstFailedEventId
            ? html`<button
                class="chat-summary-item chat-summary-link"
                title="Jump to first failed turn"
                @click=${() => this.jumpToTurn(firstFailedEventId)}
              >
                <span class="chat-summary-label">Outcome</span>
                <span class="chat-summary-value has-failures"
                  >${formatNumber(summary.okCount)} ok /
                  ${formatNumber(summary.failedCount)} failed</span
                >
              </button>`
            : html`<span class="chat-summary-item">
                <span class="chat-summary-label">Outcome</span>
                <span
                  class="chat-summary-value ${
                    summary.failedCount ? 'has-failures' : ''
                  }"
                  >${formatNumber(summary.okCount)} ok /
                  ${formatNumber(summary.failedCount)} failed</span
                >
              </span>`
        }
      </div>
    `;
  }

  private renderChatControlBar(
    turnCount: number,
    search: { shown: number; total: number } | null = null,
    shownRows = 0
  ) {
    const thresholdMax = this.getChatThresholdMax();
    const isTokens = this.chatThresholdMode === 'tokens';
    // Token thresholds are integers (step 1 keeps slider + number input exactly
    // in sync); cost steps finely so cents are reachable on the slider.
    const thresholdStep = isTokens ? 1 : 0.01;
    const thresholdMaxLabel = isTokens
      ? `${formatNumber(thresholdMax)} tok`
      : formatCost(thresholdMax);
    return html`
      <div class="chat-control-bar">
        <div class="chat-control-cluster">
          <span class="chat-control-label">Sort</span>
          <select
            class="chat-select"
            aria-label="Sort turns"
            .value=${this.chatSort}
            @change=${(event: Event) => {
              this.chatSort = (event.target as HTMLSelectElement)
                .value as ChatSort;
            }}
          >
            ${CHAT_SORTS.filter(
              ({ id }) =>
                !this.hideCost || (id !== 'costliest' && id !== 'cheapest')
            ).map(
              (option) => html`
                <option
                  value=${option.id}
                  ?selected=${this.chatSort === option.id}
                >
                  ${option.label}
                </option>
              `
            )}
          </select>
          <span class="chat-control-label">Show</span>
          <select
            class="chat-select"
            aria-label="Filter by type"
            .value=${this.chatTypeFilter}
            @change=${(event: Event) => {
              this.chatTypeFilter = (event.target as HTMLSelectElement)
                .value as ChatTypeFilter;
            }}
          >
            ${CHAT_TYPE_FILTERS.map(
              (option) => html`
                <option
                  value=${option.id}
                  ?selected=${this.chatTypeFilter === option.id}
                >
                  ${option.label}
                </option>
              `
            )}
          </select>
        </div>
        <div class="chat-control-cluster">
          <span class="chat-control-label">Hide below</span>
          <input
            class="chat-threshold-input"
            type="number"
            min="0"
            step=${thresholdStep}
            aria-label="Threshold"
            .value=${String(this.chatThreshold || '')}
            @input=${(event: Event) => {
              const value = Number((event.target as HTMLInputElement).value);
              this.setChatThreshold(value);
            }}
          />
          <sl-range
            class="chat-threshold-slider"
            aria-label="Threshold slider"
            label=${`up to ${thresholdMaxLabel}`}
            min="0"
            max=${thresholdMax}
            step=${thresholdStep}
            .value=${Math.min(this.chatThreshold, thresholdMax)}
            .tooltip=${'none'}
            @sl-input=${(event: Event) => {
              const value = Number(
                (event.target as HTMLInputElement & { value: number }).value
              );
              this.setChatThreshold(value);
            }}
          ></sl-range>
          <select
            class="chat-select"
            aria-label="Threshold unit"
            .value=${this.chatThresholdMode}
            @change=${(event: Event) => {
              this.chatThresholdMode = (event.target as HTMLSelectElement)
                .value as ChatThresholdMode;
              // Re-clamp the threshold to the new unit's slider ceiling.
              this.setChatThreshold(this.chatThreshold);
            }}
          >
            <option
              value="tokens"
              ?selected=${this.chatThresholdMode === 'tokens'}
            >
              tokens
            </option>
            ${
              this.hideCost
                ? nothing
                : html`<option
                    value="cost"
                    ?selected=${this.chatThresholdMode === 'cost'}
                  >
                    $
                  </option>`
            }
          </select>
          <span class="event-meta">
            ${formatNumber(turnCount)} turn${turnCount === 1 ? '' : 's'}
          </span>
        </div>
        <div class="chat-control-cluster">
          <input
            class="chat-search-input"
            type="search"
            placeholder="Search requests"
            aria-label="Search requests"
            .value=${this.chatSearch}
            @input=${(event: Event) => {
              this.chatSearch = (event.target as HTMLInputElement).value;
              this.chatCopied = false;
            }}
          />
          ${
            search
              ? html`<span class="event-meta chat-search-count"
                  >${formatNumber(search.shown)} of
                  ${formatNumber(search.total)}</span
                >`
              : nothing
          }
          <sl-button
            size="small"
            ?disabled=${shownRows === 0}
            @click=${() => void this.copyChatRows()}
          >
            <sl-icon slot="prefix" name="clipboard"></sl-icon>
            Copy as text
          </sl-button>
          ${
            this.chatCopied
              ? html`<span class="event-meta" role="status">Copied</span>`
              : nothing
          }
        </div>
      </div>
    `;
  }

  // The plain text a Requests row shows, used both for search and for
  // "Copy as text": a header line set (time, model, tokens) then the body.
  private chatRowText(row: ChatRow): { header: string[]; body: string[] } {
    const time = `Time: ${this.formatDateTime(row.timestamp)}`;
    if (row.turn) {
      const turn = row.turn;
      const header = turn.isActivity
        ? [time, turn.title]
        : [
            time,
            `Model: ${turn.title}`,
            `Tokens: ${formatNumber(turn.totalTokens)}`,
          ];
      const item = turn.artifact || turn.browserStep;
      const body = item
        ? [item.summary || ''].filter(Boolean)
        : turn.deltaMessages.map((message) => {
            const role = message.role || message.source || 'message';
            const text =
              this.normalizeMessageText(message) ||
              (message.redacted
                ? 'Content redacted by capture policy.'
                : 'No text content captured.');
            return `${role}: ${text}`;
          });
      return { header, body };
    }
    if (row.tool) {
      const tool = row.tool;
      return {
        header: [time, `Tool: ${tool.name}`],
        body: [
          tool.arguments ? `Arguments: ${tool.arguments}` : '',
          tool.result ? `Result: ${tool.result}` : '',
        ].filter(Boolean),
      };
    }
    const request = row.request!;
    return {
      header: [time, `Approval: ${request.tool_name}`],
      // The label the approval card shows ("Denied", "Timed out"), not the
      // raw API status.
      body: [
        approvalStateLabel(
          normalizeApprovalRequest(request, this.approvalState.now)
        ),
      ].filter(Boolean),
    };
  }

  private chatRowMatches(row: ChatRow, query: string): boolean {
    const { header, body } = this.chatRowText(row);
    // Search the row's content, not the "Time:" label it adds for copying.
    return [...header.slice(1), ...body]
      .join('\n')
      .toLocaleLowerCase()
      .includes(query);
  }

  private async copyChatRows(): Promise<void> {
    const shown = this.chatRows.shown;
    if (!shown.length) return;
    const text = shown
      .map((row) => {
        const { header, body } = this.chatRowText(row);
        return [...header, ...body].join('\n');
      })
      .join('\n\n');
    try {
      await navigator.clipboard.writeText(text);
    } catch (error) {
      this.chatCopied = false;
      console.error('Failed to copy requests to the clipboard:', error);
      this.dispatchEvent(
        new CustomEvent('show-toast', {
          bubbles: true,
          composed: true,
          detail: {
            message: 'Could not copy the requests to the clipboard.',
            variant: 'danger',
          },
        })
      );
      return;
    }
    this.chatCopied = true;
    clearTimeout(this.chatCopiedTimer);
    this.chatCopiedTimer = setTimeout(() => (this.chatCopied = false), 2000);
  }

  // Rows of the Requests tab after the type/threshold filters (total) and the
  // text search (shown), in display order.
  private get chatRows(): { shown: ChatRow[]; total: number } {
    const rows: ChatRow[] = [
      ...this.getVisibleChatTurns().map((turn) => ({
        id: turn.id,
        timestamp: turn.timestamp,
        turn,
      })),
      ...sessionTools(this.toolEvents, this.activity).map((tool) => ({
        id: tool.id,
        timestamp: tool.timestamp,
        tool,
      })),
      ...this.approvalState.requests.map((request) => ({
        id: `approval:${request.id}`,
        timestamp: request.requested_at,
        request,
      })),
    ];
    if (this.chatSort === 'newest' || this.chatSort === 'oldest')
      rows.sort(
        (a, b) =>
          (sessionTimelineTime(a.timestamp) -
            sessionTimelineTime(b.timestamp)) *
          (this.chatSort === 'newest' ? -1 : 1)
      );
    const query = this.chatSearch.trim().toLocaleLowerCase();
    return {
      shown: query
        ? rows.filter((row) => this.chatRowMatches(row, query))
        : rows,
      total: rows.length,
    };
  }

  private setChatWindow(start: number): void {
    const previous = this.chatWindowStart;
    this.chatWindowStart = Math.max(0, start);
    this.chatWindowAnchor = null;
    this.chatLatestFocusId = null;
    this.requestUpdate('chatWindowStart', previous);
  }

  private revealChatRow(matches: (row: ChatRow) => boolean): boolean {
    const rows = this.chatRows.shown;
    const index = rows.findIndex(matches);
    if (index < 0) return false;
    if (
      index < this.chatWindowStart ||
      index >= this.chatWindowStart + this.CHAT_WINDOW_SIZE
    ) {
      this.setChatWindow(
        Math.floor(index / this.CHAT_WINDOW_SIZE) * this.CHAT_WINDOW_SIZE
      );
    }
    return true;
  }

  private changeChatWindow(start: number): void {
    this.setChatWindow(start);
    void this.updateComplete.then(() => {
      const row =
        this.renderRoot.querySelector<HTMLElement>('[data-chat-row-id]');
      const target =
        row?.querySelector<HTMLElement>(
          '.chat-turn[tabindex], session-artifact-row, [tabindex], button'
        ) ?? row;
      row?.scrollIntoView({ block: 'start' });
      target?.focus({ preventScroll: true });
    });
  }

  private renderChatWindowControls(total: number, position: 'top' | 'bottom') {
    if (total <= this.CHAT_WINDOW_SIZE) return nothing;
    const start = this.chatWindowStart;
    const end = Math.min(start + this.CHAT_WINDOW_SIZE, total);
    return html`<nav
      class="chat-window-controls"
      aria-label=${position === 'top' ? 'Loaded request pages, before requests' : 'Loaded request pages, after requests'}
    >
      <sl-button
        size="small"
        ?disabled=${start === 0}
        @click=${() => this.changeChatWindow(0)}
        >First</sl-button
      >
      <sl-button
        size="small"
        ?disabled=${start === 0}
        @click=${() => this.changeChatWindow(start - this.CHAT_WINDOW_SIZE)}
        >Previous</sl-button
      >
      <span role=${position === 'top' ? 'status' : nothing}
        >${formatNumber(start + 1)}–${formatNumber(end)} of
        ${formatNumber(total)} loaded rows</span
      >
      <sl-button
        size="small"
        ?disabled=${end === total}
        @click=${() => this.changeChatWindow(end)}
        >Next</sl-button
      >
      <sl-button
        size="small"
        ?disabled=${end === total}
        @click=${() => this.changeChatWindow(Math.floor((total - 1) / this.CHAT_WINDOW_SIZE) * this.CHAT_WINDOW_SIZE)}
        >Last</sl-button
      >
    </nav>`;
  }

  private renderChatView() {
    const turnCount = this.getVisibleChatTurns().length;
    const mostExpensiveTurnId = this.getMostExpensiveTurnId();
    const { shown: rows, total } = this.chatRows;
    const searching = Boolean(this.chatSearch.trim());
    // Reuse these derived rows: checking eviction in willUpdate would derive
    // the complete transcript a second time on every focused live update.
    const focusToKeep = this.chatFocusToKeep;
    const focusedIndex = focusToKeep
      ? rows.findIndex((row) => row.id === focusToKeep.id)
      : -1;
    if (focusToKeep && focusedIndex >= this.CHAT_WINDOW_SIZE) {
      this.chatWindowAnchor ??= focusToKeep.anchor;
    }
    // Keep the first row of a historical window stable when new requests or
    // older server pages arrive. Filters intentionally start at the first match.
    if (this.chatWindowAnchor) {
      const anchor = rows.findIndex((row) => row.id === this.chatWindowAnchor);
      if (anchor >= 0) this.chatWindowStart = anchor;
    }
    this.chatWindowStart = Math.max(
      0,
      Math.min(this.chatWindowStart, rows.length - 1)
    );
    // Cost/type sorting can insert rows inside the old window, so keeping its
    // first row alone may still evict focus. Shift only enough to retain it.
    if (focusedIndex >= 0) {
      if (focusedIndex < this.chatWindowStart)
        this.chatWindowStart = focusedIndex;
      else if (focusedIndex >= this.chatWindowStart + this.CHAT_WINDOW_SIZE)
        this.chatWindowStart = focusedIndex - this.CHAT_WINDOW_SIZE + 1;
    }
    const visibleRows = rows.slice(
      this.chatWindowStart,
      this.chatWindowStart + this.CHAT_WINDOW_SIZE
    );
    this.chatWindowAnchor =
      this.chatWindowStart > 0 ? (visibleRows[0]?.id ?? null) : null;
    return html`
      <div class="panel">
        ${this.renderFocusJumpHint()} ${this.renderChatSummaryBar()}
        ${this.renderChatControlBar(
          turnCount,
          searching ? { shown: rows.length, total } : null,
          rows.length
        )}
        ${this.renderChatWindowControls(rows.length, 'top')}
        ${
          rows.length
            ? html`
                <div
                  class="chat-thread"
                  role="list"
                  aria-label="Session requests"
                  @keydown=${this.handleChatThreadKeydown}
                >
                  ${repeat(
                    visibleRows,
                    (row) => row.id,
                    (row, index) =>
                      html`<div
                        data-chat-row-id=${row.id}
                        role="listitem"
                        tabindex="-1"
                        aria-posinset=${this.chatWindowStart + index + 1}
                        aria-setsize=${rows.length}
                      >
                        ${
                          row.turn
                            ? this.renderChatTurn(row.turn, mostExpensiveTurnId)
                            : row.tool
                              ? this.renderToolRow(row.tool)
                              : this.renderApproval(row.request!)
                        }
                      </div>`
                  )}
                </div>
              `
            : html`<div class="empty">
                ${
                  searching
                    ? 'No requests match'
                    : 'No turns match the current filters.'
                }
              </div>`
        }
        ${this.renderChatWindowControls(rows.length, 'bottom')}
        ${searching || this.chatWindowStart + visibleRows.length >= rows.length ? this.renderEventPageSentinel() : nothing}
      </div>
    `;
  }

  private renderTranscriptFilterBar(rowCount: number) {
    return html`
      <div class="transcript-filter-bar">
        <sl-button-group>
          ${TRANSCRIPT_FILTERS.filter(
            ({ id }) => !this.hideCost || id !== 'costly'
          ).map(
            (filter) => html`
              <sl-button
                size="small"
                variant=${
                  this.transcriptFilter === filter.id ? 'primary' : 'default'
                }
                @click=${() => (this.transcriptFilter = filter.id)}
              >
                ${filter.label}
              </sl-button>
            `
          )}
        </sl-button-group>
        <span class="event-meta">
          ${formatNumber(rowCount)} row${rowCount === 1 ? '' : 's'}
        </span>
      </div>
    `;
  }

  private renderToolCallRow(item: RuntimeSessionActivityItem) {
    const failed = String(item.status || '')
      .toLowerCase()
      .includes('fail');
    return html`
      <div class="tool-row">
        ${recordingCue(this, item.activity_id, this.recordingSync, this.recordingEnabled)}
        <div class="tool-row-main">
          <sl-icon name="wrench-adjustable"></sl-icon>
          <span class="tool-row-name">
            ${visibleLine(item.tool_name || item.title || 'Tool call')}
          </span>
          ${
            getApprovalRepository(item.metadata)
              ? html`<repository-chip
                  .toolArgs=${item.metadata}
                ></repository-chip>`
              : nothing
          }
          ${
            item.server_name
              ? html`<span class="event-meta"
                  >${visibleLine(item.server_name)}</span
                >`
              : nothing
          }
          <span class="event-meta">${this.formatTime(item.timestamp)}</span>
        </div>
        <div class="tool-row-chips">
          ${
            item.total_tokens
              ? html`<span class="metric-pill">
                  ${formatNumber(item.total_tokens)} tok
                </span>`
              : nothing
          }
          ${
            !this.hideCost && sessionCost(item) !== null
              ? html`<span class="metric-pill">
                  ${formatCost(item.estimated_cost)}
                </span>`
              : nothing
          }
          ${
            item.status
              ? html`<sl-badge variant=${failed ? 'danger' : 'neutral'} pill>
                  ${item.status}
                </sl-badge>`
              : nothing
          }
        </div>
      </div>
    `;
  }

  private renderActivityItems() {
    const activity = this.getSupportingActivity();
    if (!activity.length) return nothing;
    const visibleActivity = activity.slice(0, this.visibleActivityCount);
    const hiddenCount = activity.length - visibleActivity.length;
    return html`
      <sl-details class="activity-group">
        <div slot="summary" class="activity-group-summary">
          <span>Supporting activity (${activity.length})</span>
          <span class="event-meta">Session lifecycle and tool activity</span>
        </div>
        <div class="supporting-note">
          Model requests are shown below as replay events. This section only
          keeps supporting activity so the timeline is not duplicated.
        </div>
        <div class="activity-list">
          ${visibleActivity.map(
            (item) => html`
              <div class="activity-event">
                <div class="event-header">
                  <div>
                    <div class="event-title">${item.title}</div>
                    <div class="event-meta">
                      ${this.formatTime(item.timestamp)} ·
                      ${item.activity_type.replace(/_/g, ' ')}
                    </div>
                  </div>
                  ${
                    item.status
                      ? html`<sl-badge pill>${item.status}</sl-badge>`
                      : nothing
                  }
                </div>
                ${
                  item.summary
                    ? html`<div class="preview">${item.summary}</div>`
                    : ''
                }
              </div>
            `
          )}
        </div>
        ${
          hiddenCount > 0
            ? html`
                <div class="detail-actions">
                  <sl-button
                    size="small"
                    @click=${() => {
                      this.visibleActivityCount += 20;
                    }}
                  >
                    Show ${Math.min(hiddenCount, 20)} more
                  </sl-button>
                </div>
              `
            : nothing
        }
      </sl-details>
    `;
  }

  render() {
    this.renderingChat = true;
    try {
      return html`${this.renderActivity()}${this.renderContent()}`;
    } finally {
      this.renderingChat = false;
      this.renderedChatTurns = null;
    }
  }

  private renderContent() {
    if (this.loading) {
      return html`
        <div class="loading">
          <sl-spinner></sl-spinner>
          <div>Loading session replay…</div>
        </div>
      `;
    }

    if (!this.session) {
      return html`<div class="empty">${this.emptyText}</div>`;
    }

    if (
      !this.events.length &&
      !this.activity.length &&
      !this.approvalState.requests.length
    ) {
      return html` <div class="empty">
        ${this.headerTransport ? 'No messages to replay.' : 'No interactions captured for this session.'}
      </div>`;
    }

    if (this.replayMode === 'replay') return this.renderReplayView();
    if (this.replayMode === 'optimize') return this.renderOptimizeView();

    // Unified sortable chat: the 'timeline'/transcript render (observer) and the
    // talk dialog's 'chat' mode both resolve here so both callers get the chat.
    return this.renderChatView();
  }
}
