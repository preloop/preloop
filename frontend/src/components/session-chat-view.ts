import { agentText } from '../utils/agent-text';
import { agentMarkdownCss } from '../utils/markdown';
import type { RecordingSync } from '../types';
import {
  recordingCue,
  recordingEventActivity,
  recordingToolActivity,
} from '../utils/recording-cue';
import { fetchWithAuth } from '../api';
import { parseUTCDate } from '../utils/date';
import { isNewConsole } from '../utils/console-preferences';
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
/**
 * Chronological conversation with named captured tools and inline approvals.
 * System/injected segments and uncorrelated historical steps remain expandable.
 * Gateway/activity props and paging remain owned by the observer; the shared
 * live controller fetches permission-gated session approvals and reconciles
 * websocket updates without replacing the scroll container.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import type { PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import type {
  FlowGatewayEvent,
  RuntimeSessionActivityItem,
  RuntimeSessionArtifactDescriptor,
} from '../types';
import type {
  TranscriptBuildResult,
  TranscriptItem,
  TranscriptMessageItem,
  TranscriptNoteDelivery,
  TranscriptStep,
  TranscriptStepGroupItem,
} from '../utils/transcript';
import { buildConversation, hasTruncationMarker } from '../utils/transcript';
import {
  TOOL_DETAIL_REQUESTED,
  requestEventDetail,
  requestToolDetails,
  withFullContent,
} from '../utils/event-details';
import { noteAuthorLabel } from '../utils/note-author';
import {
  buildSessionTurns,
  type SessionRuntime,
  type SessionTurn,
  type SessionTurnsResult,
  type TurnItem,
} from '../utils/session-turns';
import { noteReadPointLabel } from '../utils/agent-control';

/** "Note from <author> (<credential>)": a note is not an anonymous operator. */
function noteRoleLabel(note: TranscriptNoteDelivery): string {
  return `Note from ${noteAuthorLabel(note.authorDisplay, note.authorAuthMethod)}`;
}
import type { LiveSessionState } from '../utils/live-session';
import { deriveLiveSessionState } from '../utils/live-session';
import type { AgentStatus } from '../utils/agent-status';
import './agent-status-line';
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
  type ArtifactKindGroup,
} from '../utils/session-artifacts';
import { SESSION_EVENTS_PAGE_REQUESTED_EVENT } from '../utils/session-observer';
import type { AgentTurnInfo } from '../utils/agent-status';

const MESSAGE_PREVIEW_CHARS = 2000;
const STEP_PREVIEW_CHARS = 600;
/** How far from the bottom still counts as "reading the latest". */
const FOLLOW_THRESHOLD_PX = 48;
/**
 * How long after a real gesture a scroll event still counts as user intent.
 * Wheel and touch scrolling keep emitting scroll events for a few hundred ms
 * after the last input event (momentum), so the window has to outlive the
 * gesture itself.
 */
const USER_SCROLL_WINDOW_MS = 700;
/**
 * How long an expand/collapse click stops the follow re-stick. Growing a
 * message the reader just opened must not scroll it out from under them.
 */
const EXPAND_SETTLE_MS = 500;
/** Input that means the operator moved the thread themselves. */
const GESTURE_EVENTS = [
  'wheel',
  'touchstart',
  'touchmove',
  'pointerdown',
  'mousedown',
  'keydown',
] as const;

/** A turn the operator sent that the server has not echoed back yet. */
export interface PendingTalkMessage {
  id: string;
  /** Client request id bound at Enter; a retry sends the same one. */
  requestId?: string;
  text: string;
  /** Uploaded attachment ids this turn sends, kept so Retry resends them. */
  attachmentIds?: string[];
  at: string;
  /**
   * `sending` until the server answers. A command turn is then `sent`. A
   * note is `waiting` until the session's hook reads it, then `read`.
   */
  state: 'sending' | 'sent' | 'waiting' | 'read' | 'failed';
  deliveryMessage?: string;
  error?: string;
  /** Operator note id, when the line went as a note. */
  noteId?: string;
  /** Where the note was read: "tool call", "turn end", "next prompt". */
  readPoint?: string;
  /** When the note was read (ISO). */
  readAt?: string;
  /** The note is still unread after the wait the window allows an idle session. */
  stale?: boolean;
  inputMode?: 'text' | 'voice_transcript';
  /**
   * The session the turn was typed in, captured at send. Delivery and Retry
   * use it, never the composer's current session, so a turn cannot land in a
   * session the operator switched to afterwards. Null means "a new session".
   */
  targetSessionId?: string | null;
  /** Whether the turn asked for a new session, captured with the target. */
  startNewSession?: boolean;
  /** The sidecar can start sessions but does not advertise command binding. */
  legacyStart?: 'pending' | 'completed';
  /** Server command id, used to match the turn's echo in the thread. */
  commandId?: string;
}

/** Bubbled by the Retry link under a failed turn. */
export const TALK_RETRY_EVENT = 'talk-retry';

@customElement('session-chat-view')
export class SessionChatView extends LitElement {
  // `attribute: false`: these are data-only properties set via property
  // bindings; an attribute path would (de)serialize large arrays as JSON.
  @state() private approvalState: SessionApprovalState = {
    requests: [],
    canDecide: false,
    author: '',
    now: Date.now(),
  };
  private renderApproval(request: ApprovalRequest) {
    return renderSessionApproval(
      this,
      this.approvalState,
      request,
      this.approvalScopes
    );
  }
  /**
   * Whether the host handles `talk-cancel-queued`. Only then does a queued
   * prompt get a Cancel button; elsewhere it would do nothing.
   */
  @property({ type: Boolean }) canCancelQueued = false;
  /** Approval scopes beyond `once` the agent supports (session, always). */
  @property({ attribute: false }) approvalScopes: Array<'session' | 'always'> =
    [];
  @property({ attribute: false }) recordingSync: RecordingSync | undefined;
  @property({ type: Boolean }) recordingEnabled = false;
  @property({ attribute: false }) recordingActivityId: string | null = null;
  @property({ type: Boolean }) syncedRecordingPlayer = false;

  @property({ type: Boolean }) liveEnabled = true;
  /**
   * Which CLI produced the session, for the row glyphs and the footer
   * format. Empty means "infer from the hook metadata".
   */
  @property({ type: String }) runtime: SessionRuntime | '' = '';
  @property({ type: Boolean }) ended = false;
  private renderActivity() {
    if (!this.liveEnabled) return nothing;
    return renderSessionActivity(
      this,
      this.sessionId,
      this.events,
      this.activity,
      this.ended,
      this.approvalState,
      (state) => {
        this.approvalState = state;
      },
      this.hideLiveActivity
        ? null
        : { state: this.liveState, now: this.now || Date.now() },
      this.turn
    );
  }
  private get displayItems(): Array<
    | TranscriptItem
    | { type: 'tool'; key: string; tool: SessionTool }
    | { type: 'approval'; key: string; request: ApprovalRequest }
  > {
    const tools = sessionTools(this.fullEvents, this.activity, {
      useArgumentSummary: !isNewConsole(),
    });
    const items: Array<
      | TranscriptItem
      | { type: 'tool'; key: string; tool: SessionTool }
      | { type: 'approval'; key: string; request: ApprovalRequest }
    > = this.conversation.items.flatMap<TranscriptItem>((item) => {
      if (item.type !== 'steps') return [item];
      const steps = item.steps.filter(
        (step) =>
          step.kind !== 'tool_call' &&
          !(
            step.kind === 'tool_result' &&
            step.toolCallIds?.length &&
            step.toolCallIds.every((id) =>
              tools.some(
                (tool) => tool.callId === id && tool.result !== undefined
              )
            )
          )
      );
      return steps.length ? [{ ...item, steps }] : [];
    });
    for (const tool of tools) items.push({ type: 'tool', key: tool.id, tool });
    for (const request of this.approvalState.requests)
      items.push({ type: 'approval', key: `approval:${request.id}`, request });
    const covered = this.transcriptToolKeysCovered(tools);
    const visible = items.filter((item) => {
      if (item.type !== 'tool' || !('call' in item)) return true;
      return !covered.has(item.call.key);
    });
    const timestamp = (item: (typeof visible)[number]): string | null => {
      if (item.type === 'tool') {
        return 'tool' in item ? item.tool.timestamp : item.call.timestamp;
      }
      if (item.type === 'approval') return item.request.requested_at;
      if (item.type === 'steps') return item.steps[0]?.timestamp ?? null;
      return item.timestamp;
    };
    return visible.sort(
      (a, b) =>
        sessionTimelineTime(timestamp(a)) - sessionTimelineTime(timestamp(b))
    );
  }

  /**
   * A transcript tool row that `sessionTools` already folded into a captured
   * card must not also render as a second live card.
   *
   * Both producers read the same evidence, so they collide in two ways and
   * both are deduped on the one identity they share — the provider call id.
   * The gateway card (`payload.tools`, keyed `tool:<callId>`) already carries
   * the call and its result, and the transcript row for the same call is
   * keyed `gw:<callId>`; a native activity row that `sessionTools` merged
   * into that card already dropped the transcript's `act:` row. Callers keep
   * the captured card because it is also the row a native activity item
   * folds into, so the merge is not undone by dropping the transcript row.
   */
  private transcriptToolKeysCovered(tools: SessionTool[]): Set<string> {
    const covered = new Set<string>();
    for (const tool of tools) {
      const callId = tool.callId?.trim();
      if (callId) covered.add(`gw:${callId}`);
    }
    this.activity.forEach((item, index) => {
      if ((item.activity_type || '').toLowerCase() !== 'tool_call') return;
      const metadata = item.metadata ?? {};
      const callId =
        typeof metadata.tool_call_id === 'string'
          ? metadata.tool_call_id
          : undefined;
      const id = callId
        ? `tool:${callId}`
        : `native:${item.activity_id || `${item.timestamp}:${index}`}`;
      if (!tools.some((tool) => tool.id === id)) return;
      const correlationId =
        typeof metadata.correlation_id === 'string' &&
        metadata.correlation_id.trim()
          ? metadata.correlation_id.trim()
          : null;
      covered.add(
        correlationId
          ? `act:${correlationId}`
          : `act:${item.timestamp}:${index}:${item.tool_name ?? 'tool'}`
      );
    });
    return covered;
  }
  @property({ attribute: false })
  events: FlowGatewayEvent[] = [];

  /**
   * Events read in full, by id. A page has long texts shortened; opening one
   * asks the host for its event with `session-event-detail-requested`.
   */
  @property({ attribute: false })
  eventDetails: Record<string, FlowGatewayEvent> = {};

  /** `events` with the full texts of `eventDetails` put back. */
  private fullEvents: FlowGatewayEvent[] = [];

  @property({ attribute: false })
  activity: RuntimeSessionActivityItem[] = [];

  /** Session the activity belongs to; browser-step screenshots load from it. */
  @property({ type: String })
  sessionId = '';

  /** Artifact descriptors by id (sha256, lineage, availability). */
  @property({ attribute: false })
  artifacts: Record<string, RuntimeSessionArtifactDescriptor> = {};

  /** When set, the thread shows only artifact rows of this kind group. */
  @property({ type: String })
  artifactKindFilter: ArtifactKindGroup | null = null;

  /** Artifact row to highlight (search hit landing, `?artifact=`). */
  @property({ type: String })
  highlightArtifactId: string | null = null;

  @property({ type: Boolean })
  loading = false;

  @property({ type: Boolean })
  hasMoreEvents = false;

  @property({ type: Boolean })
  loadingMoreEvents = false;

  /** The open turn's reply while it streams; empty when there is none. */
  @property({ type: String })
  liveReply = '';

  /**
   * The open turn's activity line (verb and elapsed time), drawn in the
   * thread where the answer will appear. Null when nobody is working.
   */
  @property({ attribute: false })
  workingStatus: AgentStatus | null = null;

  /** A system line above the first turn, e.g. how the conversation began. */
  @property({ type: String })
  threadIntro = '';

  /** Pin the scroll position to the newest message as events stream in. */
  @property({ type: Boolean })
  followLive = false;

  @property({ type: String })
  focusTurnId: string | null = null;

  private landedFocusId: string | null = null;
  private focusTimer: number | null = null;

  @property({ type: String })
  emptyText = 'No conversation captured for this session yet.';

  /**
   * Own the viewport instead of growing the page.
   *
   * Embedded in the session widget the thread grows and the page scrolls, which
   * is right for reading a finished session. In the talk window the composer
   * must stay pinned at the bottom, so the thread scrolls inside itself and
   * offers a jump-to-latest pill when the operator has scrolled up.
   */
  @property({ type: Boolean, reflect: true })
  scrollable = false;

  /** Optimistic turns rendered after the transcript, newest last. */
  @property({ attribute: false })
  pending: PendingTalkMessage[] = [];

  /**
   * Pending approvals for THIS session, already scoped by the host.
   *
   * The chat view never fetches them itself: the session id belongs to the
   * observer, and one session's approvals must never be able to appear under
   * another. Passing them in keeps that guarantee at the single place the
   * session id is known.
   */
  @property({ attribute: false })
  pendingApprovals: Array<{
    id: string;
    status: string;
    requested_at?: string;
  }> = [];

  /**
   * True once the session itself reported that it ended, and false while the
   * realtime socket is down. Both feed the compact activity line; neither
   * changes what is rendered in the thread.
   */
  @property({ type: Boolean })
  sessionEnded = false;

  @property({ type: Boolean })
  connected = true;

  /**
   * Clock used for the activity line's elapsed readout, in epoch ms.
   * Defaults to `Date.now()`; hosts pass their own so the value stays
   * consistent with whatever they re-render on.
   */
  @property({ type: Number })
  now = 0;

  /**
   * Hide the activity line entirely. Embedded in a page that already shows
   * one, the duplicate is noise rather than signal.
   */
  @property({ type: Boolean })
  hideLiveActivity = false;

  /**
   * The session's runtime and server turn facts, for the status line in the
   * runtime's own words and the turn footer.
   */
  @property({ attribute: false })
  turn: AgentTurnInfo | null = null;

  /**
   * Derived live status, recomputed in `willUpdate` and read during render.
   *
   * Deliberately NOT reactive state: assigning a `@state` field from
   * `willUpdate` schedules a second update for every change, and the value is
   * only ever read by the render that follows. The reactive inputs
   * (`events`, `activity`, `pendingApprovals`, `connected`, `sessionEnded`)
   * are what need to trigger the render.
   */
  private liveState: LiveSessionState | null = null;

  @state()
  private atBottom = true;

  @state()
  private expandedMessageKeys = new Set<string>();

  @state()
  private expandedStepKeys = new Set<string>();

  // Rebuilt in willUpdate() only when `events`/`activity` change, NOT on
  // every render: expanding a message or toggling a step must not re-run the
  // whole O(n log n) transcript reconstruction.
  private conversation: TranscriptBuildResult = {
    items: [],
    stats: {
      promptCount: 0,
      responseCount: 0,
      stepCount: 0,
      toolResultCount: 0,
      injectedCount: 0,
      toolCallCount: 0,
      browserStepCount: 0,
      eventsWithoutRawBody: 0,
      eventsWithPartialToolResults: 0,
      toolActivityTruncated: false,
      totalEvents: 0,
    },
  };

  // What the thread held at the last follow-live scroll; scrolling happens
  // only when the conversation actually changed, never on state-only
  // re-renders. This is a signature, not a count: the talk view refetches a
  // fixed page of the newest events, so once a session is longer than one
  // page the array length stops growing while its contents keep changing.
  private lastContentSignature = '';
  private lastScrolledPendingCount = 0;
  private lastAnnouncedKey: string | null = null;
  /**
   * The `.thread` node the listeners are attached to. Not a boolean: the
   * loading and empty render branches have no `.thread`, so switching
   * sessions destroys it and Lit builds a new one. A latched boolean would
   * leave the listeners on the detached node and freeze `atBottom` for good.
   */
  private boundThread: HTMLElement | null = null;
  /** The thread node went away (loading or empty branch) and will come back. */
  private threadWasDestroyed = false;
  private contentObserver: ResizeObserver | null = null;
  private observedContent: Element | null = null;
  /**
   * When the last real user gesture on the thread happened. Negative
   * infinity, not zero: `performance.now()` starts at zero, so zero would
   * read as "a gesture just happened" for the first second of the page.
   */
  private lastGestureAt = Number.NEGATIVE_INFINITY;
  private lastTop = 0;
  private pointerDown = false;
  /** Re-sticking is paused until this timestamp (an expand/collapse click). */
  private stickPausedUntil = 0;

  @state()
  private liveAnnouncement = '';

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

      :host([scrollable]) {
        display: flex;
        flex-direction: column;
        min-height: 0;
        overflow: hidden;
        position: relative;
      }

      /*
     * Two elements, not one: the thread is the scroll viewport and the
     * content inside it is the thing whose height changes. A ResizeObserver
     * on a scroll container never fires for content growth, and content
     * growth after an update is exactly what used to leave the talk window
     * short of the bottom.
     */
      .thread {
        display: block;
      }

      .thread-content {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) 0;
      }

      :host([scrollable]) .thread {
        flex: 1;
        min-height: 0;
        overflow-y: auto;
        overscroll-behavior: contain;
      }

      :host([scrollable]) .thread-content {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      }

      .jump-latest {
        bottom: var(--sl-spacing-small);
        left: 50%;
        position: absolute;
        transform: translateX(-50%);
        z-index: 1;
        --console-button-face: var(--sl-panel-background-color);
        --console-button-face-hover: var(--sl-color-neutral-100);
      }

      .jump-latest::part(base) {
        border-radius: 999px;
      }

      .pending-error {
        align-items: center;
        color: var(--sl-color-danger-700);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-2x-small);
      }

      .bubble.pending {
        opacity: 0.72;
      }

      .live-region {
        clip: rect(0 0 0 0);
        clip-path: inset(50%);
        height: 1px;
        overflow: hidden;
        position: absolute;
        white-space: nowrap;
        width: 1px;
      }

      .empty,
      .loading {
        color: var(--sl-color-neutral-600);
        padding: var(--sl-spacing-x-large);
        text-align: center;
      }

      .coverage-note {
        background: var(--sl-color-neutral-50);
        border: 1px solid var(--sl-color-neutral-200);
        border-left: 3px solid var(--sl-color-amber-400, #f5c518);
        border-radius: 4px;
        color: var(--sl-color-neutral-700);
        font-size: var(--sl-font-size-x-small);
        line-height: 1.5;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .bubble {
        border-radius: var(--sl-border-radius-large);
        max-width: 88%;
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
      }

      .bubble.user {
        align-self: flex-end;
        background: var(--sl-color-primary-100);
        border: 1px solid var(--sl-color-primary-200);
      }

      .bubble.agent {
        align-self: flex-start;
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
      }

      .queue-cancel {
        font: inherit;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-link-color, var(--sl-color-primary-600));
        background: none;
        border: none;
        padding: 0;
        cursor: pointer;
      }
      .bubble-thumb-name {
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color);
      }
      .bubble-attachments {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-x-small);
      }
      .bubble-thumb {
        max-width: 160px;
        max-height: 160px;
        border-radius: var(--sl-border-radius-medium);
        object-fit: cover;
      }
      .bubble.operator {
        align-self: flex-end;
        background: var(--sl-color-success-100, #e6f6ec);
        border: 1px solid var(--sl-color-success-200, #bfe8cd);
      }

      .bubble.failed {
        border-color: var(--sl-color-danger-300);
      }

      .queue-chip {
        background: rgba(242, 169, 59, 0.15);
        border: 1px solid #f2a93b;
        border-radius: 999px;
        color: #f2a93b;
        font-size: 11px;
        font-weight: 600;
        padding: 1px 8px;
      }

      .bubble-meta {
        align-items: center;
        color: var(--sl-color-neutral-600);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-x-small);
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .bubble-role {
        font-weight: var(--sl-font-weight-semibold);
        text-transform: capitalize;
      }

      .bubble-text {
        color: var(--sl-color-neutral-900);
        /* Prose is body face; mono is for commands and telemetry only. */
        font-family: inherit;
        font-size: var(--sl-font-size-small);
        line-height: 1.55;
        margin: 0;
        overflow-wrap: anywhere;
        white-space: pre-wrap;
      }
      /* Rendered Markdown spaces its own blocks. */
      .bubble-text.markdown-body {
        white-space: normal;
      }

      .steps {
        align-self: stretch;
        border: 1px dashed var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-50);
        margin: 0 var(--sl-spacing-medium);
      }

      .steps::part(summary) {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      }

      .steps::part(content) {
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small)
          var(--sl-spacing-small);
      }

      .steps-summary {
        align-items: center;
        display: inline-flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }

      .step {
        border-left: 2px solid var(--sl-color-neutral-300);
        margin: var(--sl-spacing-x-small) 0;
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
      }

      .step-header {
        align-items: center;
        color: var(--sl-color-neutral-700);
        display: flex;
        flex-wrap: wrap;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-x-small);
      }

      .step-label {
        font-weight: var(--sl-font-weight-semibold);
      }

      .step-kind-tool_call .step-label,
      .step-kind-tool_result .step-label {
        color: var(--sl-color-primary-700);
      }

      .step-kind-injected .step-label {
        color: var(--sl-color-warning-700);
      }

      .step-text {
        color: var(--sl-color-neutral-700);
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-small);
        line-height: 1.5;
        margin: var(--sl-spacing-2x-small) 0 0;
        overflow-wrap: anywhere;
        white-space: pre-wrap;
      }

      .artifact-item {
        margin: 0.25rem 0;
      }
      [data-focus-id] {
        scroll-margin-top: 80px;
      }
      .jump-highlight {
        outline: 3px solid var(--sl-color-primary-300);
        outline-offset: 1px;
      }
      .turn {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }
      .turn-footer {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        margin: 0 var(--sl-spacing-medium);
      }
      .turn-footer.interrupted {
        color: var(--sl-color-warning-700);
      }
      .session-context {
        align-self: stretch;
        margin: 0 var(--sl-spacing-medium);
      }
      .session-context::part(summary) {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
      }
      .artifact-filter-note {
        font-size: 0.8rem;
        color: var(--sl-color-neutral-600);
        margin: 0.25rem 0 0.5rem;
      }
      .browser-step-item {
        margin: 0.25rem 0;
        border-radius: 8px;
      }
      .browser-step-item:focus {
        outline: 2px solid var(--sl-color-primary-400, #60a5fa);
        outline-offset: 2px;
      }
      .thread-intro {
        align-self: center;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 13px);
        text-align: center;
      }

      .divider {
        align-items: center;
        color: var(--console-meta-color);
        display: flex;
        font-size: var(--sl-font-size-x-small);
        gap: var(--sl-spacing-small);
        text-transform: uppercase;
        letter-spacing: 0.05em;
      }

      .divider::before,
      .divider::after {
        background: var(--sl-color-neutral-200);
        content: '';
        flex: 1;
        height: 1px;
      }

      /* A one-line link, not a button row: it must not push the first turn
       below the fold (#1689). */
      .load-earlier {
        align-self: center;
        background: none;
        border: none;
        color: var(--sl-color-primary-600);
        cursor: pointer;
        font: inherit;
        font-size: var(--sl-font-size-x-small);
        line-height: 1.2;
        padding: 0;
      }
      .load-earlier[disabled] {
        color: var(--console-meta-color);
        cursor: progress;
      }

      .inline-toggle {
        background: none;
        border: none;
        color: var(--sl-color-primary-600);
        cursor: pointer;
        font: inherit;
        font-size: var(--sl-font-size-x-small);
        padding: 0;
        text-decoration: underline;
      }
    `,
  ];

  constructor() {
    super();
    this.addEventListener(
      TOOL_DETAIL_REQUESTED,
      requestToolDetails(this, () => this.fullEvents)
    );
  }

  willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('sessionId'))
      this.approvalState = {
        requests: [],
        canDecide: false,
        author: '',
        now: Date.now(),
      };
    // Another session is another conversation: where the reader had scrolled
    // to in the old one means nothing here, so it opens at the latest turn
    // with no jump pill left over from before.
    if (changed.has('sessionId') && changed.get('sessionId') !== undefined) {
      this.atBottom = true;
    }
    if (
      changed.has('events') ||
      changed.has('activity') ||
      changed.has('eventDetails')
    ) {
      this.fullEvents = withFullContent(this.events, this.eventDetails);
      this.conversation = buildConversation(this.fullEvents, this.activity);
      // Screen readers get the agent's reply, not the whole thread: the last
      // message is the only thing that changed for the person listening.
      const messages = this.conversation.items.filter(
        (item): item is TranscriptMessageItem =>
          item.type === 'message' && item.kind === 'agent_response'
      );
      const latest = messages[messages.length - 1];
      if (latest && latest.key !== this.lastAnnouncedKey) {
        this.lastAnnouncedKey = latest.key;
        this.liveAnnouncement = latest.text
          ? `Agent replied: ${latest.text.slice(0, 400)}`
          : 'Agent replied.';
      }
    }
    if (
      changed.has('events') ||
      changed.has('activity') ||
      changed.has('pendingApprovals') ||
      changed.has('sessionEnded') ||
      changed.has('connected')
    ) {
      this.liveState = deriveLiveSessionState({
        events: this.events,
        activity: this.activity,
        pendingApprovals: this.pendingApprovals,
        ended: this.sessionEnded,
        connected: this.connected,
        now: this.now || Date.now(),
      });
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    // Keyboard scrolling (arrows, PageDown, Home/End) targets whatever has
    // focus inside the thread, so the host is where it can always be seen.
    this.addEventListener('keydown', this.markGesture);
    window.addEventListener('pointerup', this.handlePointerUp);
    window.addEventListener('pointercancel', this.handlePointerUp);
    // The release half of a scrollbar-thumb drag is a `mouseup` as well.
    window.addEventListener('mouseup', this.handlePointerUp);
    // A drag released outside the window never fires up events; blur unlatches
    // `pointerDown` so a later layout scroll is not treated as a gesture.
    window.addEventListener('blur', this.handlePointerUp);
  }

  updated(changed: PropertyValues<this>): void {
    this.bindThread();
    if (changed.has('focusTurnId') || changed.has('sessionId'))
      this.landedFocusId = null;
    if (this.focusTurnId && this.landedFocusId !== this.focusTurnId) {
      const row = [
        ...this.renderRoot.querySelectorAll<HTMLElement>('[data-focus-id]'),
      ].find(
        (node) =>
          node.dataset.focusId === this.focusTurnId ||
          node.dataset.usageId === this.focusTurnId ||
          node.dataset.noteId === this.focusTurnId
      );
      if (row) {
        this.landedFocusId = this.focusTurnId;
        this.renderRoot
          .querySelectorAll('.jump-highlight')
          .forEach((node) => node.classList.remove('jump-highlight'));
        const disclosure = row.closest('sl-details') as
          | (HTMLElement & {
              open: boolean;
              updateComplete: Promise<boolean>;
              show: () => Promise<void>;
            })
          | null;
        const focusId = this.focusTurnId;
        const land = () => {
          if (!row.isConnected || this.focusTurnId !== focusId) return;
          row.scrollIntoView({ block: 'start', behavior: 'instant' });
          row.classList.add('jump-highlight');
          if (this.focusTimer !== null) window.clearTimeout(this.focusTimer);
          this.focusTimer = window.setTimeout(
            () => row.classList.remove('jump-highlight'),
            2000
          );
        };
        if (disclosure && !disclosure.open)
          void disclosure.updateComplete
            .then(() => disclosure.show())
            .then(land);
        else land();
      }
    }
    if (this.focusTurnId) return;
    // A turn the operator just typed always pulls the thread down: they are
    // looking at what they sent.
    const pendingGrew = this.pending.length > this.lastScrolledPendingCount;
    this.lastScrolledPendingCount = this.pending.length;
    const signature = this.contentSignature();
    const contentChanged = signature !== this.lastContentSignature;
    this.lastContentSignature = signature;
    if (!this.followLive) return;
    // Scroll only when the conversation changed (or follow-live was just
    // switched on); a scrollTop write on every update would force a reflow
    // and yank the view each time the user expands a message they are
    // reading.
    const sessionChanged =
      changed.has('sessionId') && changed.get('sessionId') !== undefined;
    if (
      !contentChanged &&
      !pendingGrew &&
      !sessionChanged &&
      !changed.has('followLive')
    )
      return;
    // Someone who scrolled up to re-read is not interrupted; the pill takes
    // them back when they want it.
    if (this.scrollable && !this.atBottom && !pendingGrew) return;
    this.scrollToLatest();
  }

  disconnectedCallback(): void {
    for (const src of this.thumbnails.values()) {
      if (src) URL.revokeObjectURL(src);
    }
    this.thumbnails.clear();
    if (this.focusTimer !== null) window.clearTimeout(this.focusTimer);
    this.removeEventListener('keydown', this.markGesture);
    window.removeEventListener('pointerup', this.handlePointerUp);
    window.removeEventListener('pointercancel', this.handlePointerUp);
    window.removeEventListener('mouseup', this.handlePointerUp);
    window.removeEventListener('blur', this.handlePointerUp);
    this.releaseThread();
    this.contentObserver?.disconnect();
    this.contentObserver = null;
    this.observedContent = null;
    super.disconnectedCallback();
  }

  /** What the thread is showing right now, cheap enough to compare per update. */
  private contentSignature(): string {
    const items = this.displayItems;
    const last = items[items.length - 1];
    return `${items.length}|${last ? last.key : ''}|${this.events.length}|${
      this.activity.length
    }|${this.liveReply.length}|${this.liveReply.slice(-64)}|${
      this.workingStatus ? 'working' : ''
    }|${this.threadIntro}`;
  }

  /**
   * Attach scroll/gesture listeners and the size observer to the current
   * `.thread`, re-attaching whenever Lit replaces it (loading and empty
   * branches remove it, and a session switch goes through both).
   */
  private bindThread(): void {
    const thread = this.renderRoot.querySelector(
      '.thread'
    ) as HTMLElement | null;
    if (thread !== this.boundThread) {
      if (this.boundThread && !thread) this.threadWasDestroyed = true;
      this.releaseThread();
      this.boundThread = thread;
      // A rebuilt thread is a different conversation (the talk view empties
      // events when it follows the agent into a new session), so following
      // resumes whether or not the reader had scrolled up in the old one.
      if (thread && this.threadWasDestroyed) {
        this.threadWasDestroyed = false;
        if (this.followLive) this.atBottom = true;
      }
      if (thread && this.scrollable) {
        thread.addEventListener('scroll', this.handleScroll, { passive: true });
        for (const type of GESTURE_EVENTS) {
          thread.addEventListener(type, this.markGesture, { passive: true });
        }
      }
    }
    this.observeContent();
  }

  private releaseThread(): void {
    const thread = this.boundThread;
    if (!thread) return;
    thread.removeEventListener('scroll', this.handleScroll);
    for (const type of GESTURE_EVENTS) {
      thread.removeEventListener(type, this.markGesture);
    }
    if (this.observedContent) {
      this.contentObserver?.unobserve(this.observedContent);
      this.observedContent = null;
    }
    this.contentObserver?.unobserve(thread);
    this.boundThread = null;
  }

  /**
   * Follow the thread's own height and its content's height. Content that
   * grows after the update that scrolled (Shoelace elements rendering in
   * their own cycle, fonts, images, a `<pre>` reflowing) would otherwise
   * leave the view a few hundred pixels short of the bottom, and the viewport
   * shrinking (the composer growing, the follow banner appearing, a window
   * resize) would do the same.
   */
  private observeContent(): void {
    if (!this.scrollable || !this.boundThread) return;
    const content = this.renderRoot.querySelector('.thread-content');
    if (!content || content === this.observedContent) return;
    if (!this.contentObserver) {
      this.contentObserver = new ResizeObserver(() => this.stickIfFollowing());
    }
    if (this.observedContent)
      this.contentObserver.unobserve(this.observedContent);
    this.contentObserver.observe(content);
    this.contentObserver.observe(this.boundThread);
    this.observedContent = content;
  }

  private markGesture = (event?: Event): void => {
    // Chromium fires `mousedown` and no `pointerdown` when the press lands on
    // the scrollbar itself, so a thumb drag has to hold the flag too. Without
    // it a reader who grabs the thumb, pauses past the gesture window, then
    // drags would be snapped back to the bottom.
    if (event?.type === 'pointerdown' || event?.type === 'mousedown')
      this.pointerDown = true;
    this.lastGestureAt = performance.now();
  };

  private handlePointerUp = (): void => {
    if (!this.pointerDown) return;
    this.pointerDown = false;
    this.lastGestureAt = performance.now();
  };

  /** Did the operator's own hands move the thread just now? */
  private gestureInFlight(): boolean {
    if (this.pointerDown) return true;
    return performance.now() - this.lastGestureAt <= USER_SCROLL_WINDOW_MS;
  }

  private handleScroll = (event: Event): void => {
    const thread = event.currentTarget as HTMLElement;
    const distance =
      thread.scrollHeight - thread.scrollTop - thread.clientHeight;
    const movedUp = thread.scrollTop < this.lastTop;
    this.lastTop = thread.scrollTop;
    if (distance <= FOLLOW_THRESHOLD_PX) {
      // Scrolling back to the bottom always resumes following, however the
      // view got there.
      if (!this.atBottom) this.atBottom = true;
      return;
    }
    if (!this.atBottom) return;
    if (this.followLive && !(movedUp && this.gestureInFlight())) {
      // Layout moved the viewport, not the reader: a growing composer, an
      // inserted banner, a resize, our own write racing a height change.
      // A large reply landing during a scroll down looks the same.
      // Following is not something the page gets to switch off. Only a live
      // thread is put back; a static one is the reader's to move.
      this.stickToBottom();
      return;
    }
    this.atBottom = false;
  };

  /** Re-pin the viewport without touching follow state. */
  private stickToBottom(): void {
    const thread = this.boundThread;
    if (!thread) return;
    thread.scrollTop = thread.scrollHeight;
    this.lastTop = thread.scrollTop;
  }

  private stickIfFollowing(): void {
    if (!this.followLive || !this.scrollable || !this.atBottom) return;
    if (performance.now() < this.stickPausedUntil) return;
    this.stickToBottom();
  }

  /** Public so the talk page can snap the thread down after it loads. */
  public scrollToLatest(): void {
    const thread =
      this.boundThread ??
      (this.renderRoot.querySelector('.thread') as HTMLElement | null);
    if (!thread) return;
    thread.scrollTop = thread.scrollHeight;
    this.lastTop = thread.scrollTop;
    this.atBottom = true;
  }

  private formatTime(value: string | null): string {
    if (!value) return '';
    const parsed = parseUTCDate(value);
    if (Number.isNaN(parsed.getTime())) return value;
    return parsed.toLocaleTimeString();
  }

  private toggleMessage(item: TranscriptMessageItem): void {
    this.pauseSticking();
    const next = new Set(this.expandedMessageKeys);
    if (next.has(item.key)) next.delete(item.key);
    else {
      next.add(item.key);
      this.requestFullText(item.text, item.event?.id);
    }
    this.expandedMessageKeys = next;
  }

  private toggleStep(step: TranscriptStep): void {
    this.pauseSticking();
    const next = new Set(this.expandedStepKeys);
    if (next.has(step.key)) next.delete(step.key);
    else {
      next.add(step.key);
      this.requestFullText(step.text, step.eventId);
    }
    this.expandedStepKeys = next;
  }

  private requestFullText(text: string, eventId: string | undefined): void {
    if (eventId && hasTruncationMarker(text)) requestEventDetail(this, eventId);
  }

  /**
   * Opening a message the reader is looking at grows the thread, and growing
   * the thread re-sticks it to the bottom. That would scroll the thing they
   * just opened out of view, so the observer keeps its hands off for a moment.
   */
  private pauseSticking(): void {
    this.stickPausedUntil = performance.now() + EXPAND_SETTLE_MS;
  }

  private requestEarlierEvents(): void {
    this.dispatchEvent(
      new CustomEvent(SESSION_EVENTS_PAGE_REQUESTED_EVENT, {
        bubbles: true,
        composed: true,
      })
    );
  }

  private renderClampedText(
    text: string,
    item: TranscriptMessageItem,
    limit: number,
    expanded: boolean,
    className: string,
    markdown = false
  ) {
    const isLong =
      text.length > limit || Boolean(item.event && hasTruncationMarker(text));
    const shown =
      text.length > limit && !expanded ? `${text.slice(0, limit)}…` : text;
    return html`
      ${markdown ? agentText(shown, className) : html`<pre class=${className}>${shown}</pre>`}
      ${
        isLong
          ? html`
              <button
                class="inline-toggle"
                type="button"
                @click=${() => this.toggleMessage(item)}
              >
                ${expanded ? 'Show less' : 'Show full message'}
              </button>
            `
          : nothing
      }
    `;
  }

  private renderMessage(item: TranscriptMessageItem) {
    const recordingId = recordingEventActivity(item.event, this.recordingSync);
    const bubbleClass =
      item.kind === 'user_prompt'
        ? 'user'
        : item.kind === 'operator'
          ? 'operator'
          : item.kind === 'tool_output'
            ? 'tool-output'
            : 'agent';
    const displayText = item.text
      ? item.text
      : item.redacted
        ? 'Content redacted by capture policy.'
        : 'No text content captured.';
    return html`
      <div
        class="bubble ${bubbleClass} ${item.failed ? 'failed' : ''}"
        data-kind=${item.kind}
        data-focus-id=${item.activityId || item.event?.id || nothing}
        data-usage-id=${item.event?.payload?.api_usage_id || nothing}
        data-note-id=${item.note?.noteId || nothing}
        data-recording-activity=${recordingId ?? nothing}
      >
        <div class="bubble-meta">
          <span class="bubble-role">
            ${
              item.kind === 'user_prompt'
                ? 'You'
                : item.kind === 'tool_output'
                  ? item.originLabel || 'Tool output'
                  : item.note
                    ? noteRoleLabel(item.note)
                    : item.kind === 'operator'
                      ? 'You'
                      : 'Agent'
            }
          </span>
          <span>${this.formatTime(item.timestamp)}</span>
          ${recordingCue(this, recordingId, this.recordingSync, this.recordingEnabled)}
          ${
            item.note
              ? html`<span data-testid="note-read-at"
                  >Read at ${noteReadPointLabel(item.note.deliveryEvent)}</span
                >`
              : nothing
          }
          ${
            typeof item.note?.turnIndex === 'number'
              ? html`<span data-testid="note-turn"
                  >Delivered at turn ${item.note.turnIndex}</span
                >`
              : nothing
          }
          ${
            item.promptDelivery
              ? html`<span class="queue-chip"
                  >${item.promptDelivery === 'queued' ? 'Queued, runs when this step finishes' : 'Sent'}</span
                >`
              : item.queued
                ? html`<span class="queue-chip">Queued</span>`
                : nothing
          }
          ${
            this.canCancelQueued &&
            item.kind === 'operator' &&
            item.commandId &&
            (item.queued || item.promptDelivery === 'queued')
              ? html`<button
                  class="queue-cancel"
                  type="button"
                  data-testid="cancel-queued"
                  @click=${() => this.cancelQueued(item.commandId as string)}
                >
                  Cancel
                </button>`
              : nothing
          }
          ${
            item.redacted
              ? html`<sl-badge variant="warning" pill>Redacted</sl-badge>`
              : nothing
          }
          ${
            item.truncated
              ? html`<sl-badge variant="warning" pill>Truncated</sl-badge>`
              : nothing
          }
          ${
            item.failed
              ? html`<sl-badge variant="danger" pill>Failed</sl-badge>`
              : nothing
          }
        </div>
        ${this.renderClampedText(
          displayText,
          item,
          MESSAGE_PREVIEW_CHARS,
          this.expandedMessageKeys.has(item.key),
          'bubble-text',
          bubbleClass === 'agent' && !!item.text
        )}
        ${
          item.attachments?.some((a) => a.contentType.startsWith('image/'))
            ? html`<div class="bubble-attachments">
                ${item.attachments
                  .filter((a) => a.contentType.startsWith('image/'))
                  .map((a) =>
                    this.thumbnailSrc(a.url)
                      ? html`<img
                          class="bubble-thumb"
                          src=${this.thumbnailSrc(a.url)}
                          alt=${a.filename}
                        />`
                      : html`<span class="bubble-thumb-name"
                          >${a.filename}</span
                        >`
                  )}
              </div>`
            : nothing
        }
      </div>
    `;
  }

  /** Object URLs of loaded thumbnails; `''` while loading or after a miss. */
  private thumbnails = new Map<string, string>();

  /**
   * The image source for an attachment thumbnail. The preview route needs the
   * viewer's credentials, which an `<img>` cannot send, so the bytes are
   * fetched once and shown from an object URL. An expired attachment falls
   * back to its filename.
   */
  private thumbnailSrc(url: string): string {
    const known = this.thumbnails.get(url);
    if (known !== undefined) return known;
    this.thumbnails.set(url, '');
    void fetchWithAuth(url, { passive: true })
      .then(async (response) => {
        if (!response.ok) return;
        this.thumbnails.set(url, URL.createObjectURL(await response.blob()));
        this.requestUpdate();
      })
      .catch(() => undefined);
    return '';
  }

  /** Ask the Talk view to take a queued prompt back out of the queue. */
  private cancelQueued(commandId: string): void {
    this.dispatchEvent(
      new CustomEvent('talk-cancel-queued', {
        detail: { commandId },
        bubbles: true,
        composed: true,
      })
    );
  }

  private describeSteps(steps: TranscriptStep[]): string {
    const counts = new Map<string, number>();
    for (const step of steps) {
      const label =
        step.kind === 'tool_call'
          ? 'tool call'
          : step.kind === 'tool_result'
            ? 'tool result'
            : step.kind === 'injected'
              ? 'injected segment'
              : step.kind === 'system'
                ? 'system segment'
                : 'agent step';
      counts.set(label, (counts.get(label) || 0) + 1);
    }
    return Array.from(counts.entries())
      .map(([label, count]) => `${count} ${label}${count === 1 ? '' : 's'}`)
      .join(' · ');
  }

  private renderStep(step: TranscriptStep) {
    const expanded = this.expandedStepKeys.has(step.key);
    const displayText = step.text
      ? step.text
      : step.redacted
        ? 'Content redacted by capture policy.'
        : '';
    return html`
      <div
        class="step step-kind-${step.kind}"
        data-focus-id=${step.activityId || nothing}
      >
        <div class="step-header">
          <span class="step-label">${step.label}</span>
          ${
            getApprovalRepository(step.repositoryArgs)
              ? html`<repository-chip
                  .toolArgs=${step.repositoryArgs}
                ></repository-chip>`
              : nothing
          }
          ${step.serverName ? html`<span>${step.serverName}</span>` : nothing}
          <span>${this.formatTime(step.timestamp)}</span>
          ${
            step.status
              ? html`<sl-badge
                  pill
                  variant=${
                    step.status.toLowerCase().includes('fail')
                      ? 'danger'
                      : 'neutral'
                  }
                  >${step.status}</sl-badge
                >`
              : nothing
          }
          ${
            step.kind === 'injected'
              ? html`<sl-badge variant="warning" pill>Injected</sl-badge>`
              : nothing
          }
          ${
            step.truncated || hasTruncationMarker(step.text)
              ? html`<sl-badge
                  variant="warning"
                  pill
                  data-testid="step-truncated"
                  title="Stored shortened: the middle of this text was removed"
                  >Truncated</sl-badge
                >`
              : nothing
          }
          ${
            !step.detectionExact
              ? html`<sl-badge
                  variant="neutral"
                  pill
                  title="Classified by pattern, not by message structure"
                >
                  pattern match
                </sl-badge>`
              : nothing
          }
          ${
            displayText.length > STEP_PREVIEW_CHARS ||
            (step.eventId && hasTruncationMarker(step.text))
              ? html`
                  <button
                    class="inline-toggle"
                    type="button"
                    @click=${() => this.toggleStep(step)}
                  >
                    ${expanded ? 'Show less' : 'Show all'}
                  </button>
                `
              : nothing
          }
        </div>
        ${
          displayText
            ? // prettier-ignore
              html`
                <pre class="step-text">
${
                    displayText.length > STEP_PREVIEW_CHARS && !expanded
                      ? `${displayText.slice(0, STEP_PREVIEW_CHARS)}…`
                      : displayText
                  }</pre>
              `
            : nothing
        }
      </div>
    `;
  }

  private renderStepGroup(item: TranscriptStepGroupItem) {
    return html`
      <sl-details class="steps">
        <span slot="summary" class="steps-summary">
          <sl-icon name="three-dots"></sl-icon>
          ${item.steps.length} step${item.steps.length === 1 ? '' : 's'}:
          ${this.describeSteps(item.steps)}
        </span>
        ${item.steps.map((step) => this.renderStep(step))}
      </sl-details>
    `;
  }

  /** Scroll the row of one browser step into view and focus it. */
  scrollToBrowserStep(key: string): boolean {
    const row = this.renderRoot.querySelector<HTMLElement>(
      `[data-browser-step-key="${key}"]`
    );
    if (!row) return false;
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    row.focus({ preventScroll: true });
    return true;
  }

  /** Scroll one artifact row into view and focus it. */
  scrollToArtifact(artifactId: string): boolean {
    const row = this.renderRoot.querySelector<HTMLElement>(
      `[data-artifact-key="${artifactRowKey(artifactId)}"] session-artifact-row`
    );
    if (!row) return false;
    row.scrollIntoView({ behavior: 'smooth', block: 'center' });
    row.focus({ preventScroll: true });
    return true;
  }

  private renderArtifact(activity: RuntimeSessionActivityItem) {
    const meta = artifactRowMetadata(activity);
    if (!meta) return nothing;
    const view = artifactView(activity, this.artifacts[meta.id]);
    if (!view) return nothing;
    const parent = view.parentArtifactId
      ? this.artifacts[view.parentArtifactId]
      : null;
    return html`<div
      class="artifact-item"
      data-artifact-key=${artifactRowKey(meta.id)}
    >
      <session-artifact-row
        .syncedRecordingPlayer=${this.syncedRecordingPlayer}
        .item=${activity}
        .artifact=${view}
        .sessionId=${this.sessionId}
        .parentName=${parent?.name || ''}
        ?highlighted=${this.highlightArtifactId === meta.id}
      ></session-artifact-row>
    </div>`;
  }

  private passesArtifactFilter(
    item: (typeof this.displayItems)[number]
  ): boolean {
    if (!this.artifactKindFilter) return true;
    if (item.type === 'browser_step') {
      return (
        this.artifactKindFilter === 'screenshot' &&
        browserStepHasScreenshot(item.activity)
      );
    }
    if (item.type !== 'artifact') return false;
    const meta = artifactRowMetadata(item.activity);
    const view = meta
      ? artifactView(item.activity, this.artifacts[meta.id])
      : null;
    return view?.group === this.artifactKindFilter;
  }

  private renderItem(item: (typeof this.displayItems)[number]) {
    if (item.type === 'tool') {
      if ('tool' in item) {
        return html`<session-tool-card .tool=${item.tool}></session-tool-card>`;
      }
      return html`<session-tool-card .call=${item.call}></session-tool-card>`;
    }
    if (item.type === 'approval') return this.renderApproval(item.request);
    if (item.type === 'message') return this.renderMessage(item);
    if (item.type === 'artifact') return this.renderArtifact(item.activity);
    if (item.type === 'steps') return this.renderStepGroup(item);
    if (item.type === 'browser_step') {
      return html`<div
        class="browser-step-item ${item.activity.activity_id === this.recordingActivityId ? 'recording-current' : ''}"
        data-recording-activity=${item.activity.activity_id ?? nothing}
        tabindex="-1"
        data-browser-step-key=${browserStepKey(item.activity)}
      >
        ${recordingCue(this, item.activity.activity_id, this.recordingSync, this.recordingEnabled)}
        <browser-step-row
          .item=${item.activity}
          .sessionId=${this.sessionId}
        ></browser-step-row>
      </div>`;
    }
    return html`
      <div class="divider">
        ${item.label}
        ${item.timestamp ? html`· ${this.formatTime(item.timestamp)}` : nothing}
      </div>
    `;
  }

  /** Turn model, rebuilt only with the transcript (see willUpdate). */
  private turnsCache: { source: unknown; result: SessionTurnsResult } | null =
    null;

  private get sessionTurns(): SessionTurnsResult {
    const items = this.displayItems;
    const signature = items.map((item) => item.key).join('|');
    const source = `${signature}#${this.runtime}`;
    if (
      this.turnsCache &&
      this.turnsCache.source === source &&
      this.turnsBuiltFrom === this.conversation &&
      this.turnsActivity === this.activity &&
      this.turnsApprovals === this.approvalState
    )
      return this.turnsCache.result;
    const result = buildSessionTurns(items, {
      activity: this.activity,
      runtime: this.runtime || undefined,
    });
    this.turnsCache = { source, result };
    this.turnsBuiltFrom = this.conversation;
    this.turnsActivity = this.activity;
    this.turnsApprovals = this.approvalState;
    return result;
  }
  private turnsBuiltFrom: unknown = null;
  private turnsActivity: unknown = null;
  private turnsApprovals: unknown = null;

  private renderTurnItem(item: TurnItem) {
    if (item.type === 'row') {
      const activityId = recordingToolActivity(
        item.key,
        item.callId,
        this.activity,
        item.mergedKeys
      );
      return html`<div
        data-recording-activity=${activityId ?? nothing}
        data-focus-id=${activityId ?? nothing}
      >
        ${recordingCue(this, activityId, this.recordingSync, this.recordingEnabled)}<session-tool-card
          .row=${item}
        ></session-tool-card>
      </div>`;
    }
    return this.renderItem(item as (typeof this.displayItems)[number]);
  }

  private renderTurn(turn: SessionTurn) {
    return html`<div class="turn" data-testid="session-turn">
      ${turn.prompt ? this.renderMessage(turn.prompt) : nothing}
      ${repeat(
        turn.items,
        (item) => item.key,
        (item) => this.renderTurnItem(item)
      )}
      ${
        turn.footer
          ? html`<div
              class="turn-footer ${turn.footer.interrupted ? 'interrupted' : ''}"
              data-testid="turn-footer"
              title=${parseUTCDate(turn.footer.endedAt).toLocaleString()}
            >
              ${turn.footer.text}
            </div>`
          : nothing
      }
    </div>`;
  }

  private renderSessionContext(context: TranscriptMessageItem[]) {
    if (!context.length) return nothing;
    return html`<sl-details
      class="session-context"
      data-testid="session-context"
      @sl-show=${() =>
        context.forEach((item) =>
          this.requestFullText(item.text, item.event?.id)
        )}
    >
      <span slot="summary"
        >Session context · ${context.length}
        message${context.length === 1 ? '' : 's'}</span
      >
      ${context.map(
        (item) =>
          html`<pre
            class="step-text"
            data-role=${item.role}
            data-focus-id=${item.activityId || item.event?.id || nothing}
            data-usage-id=${item.event?.payload?.api_usage_id || nothing}
            data-note-id=${item.note?.noteId || nothing}
          >
${item.text}</pre>`
      )}
    </sl-details>`;
  }

  private renderLiveReply() {
    if (!this.liveReply && !this.workingStatus) return nothing;
    return html`<div
      class="bubble agent ${this.liveReply ? '' : 'working'}"
      data-kind="live-reply"
      data-testid=${this.liveReply ? 'live-reply' : 'working-indicator'}
    >
      <div class="bubble-meta">
        <span class="bubble-role">Agent</span>
        ${
          this.workingStatus
            ? html`<agent-status-line
                role="status"
                .status=${this.workingStatus}
              ></agent-status-line>`
            : html`<span>Writing...</span>`
        }
      </div>
      ${
        this.liveReply
          ? html`${agentText(this.liveReply, 'bubble-text')}`
          : nothing
      }
    </div>`;
  }

  private renderPending(message: PendingTalkMessage) {
    return html`
      <div
        class="bubble operator pending ${message.state === 'failed' ? 'failed' : ''}"
        data-kind="pending"
        data-pending-state=${message.state}
      >
        <div class="bubble-meta">
          <span class="bubble-role">You</span>
          <span>${this.formatTime(message.at)}</span>
          ${
            message.state === 'sent' &&
            message.startNewSession &&
            !message.targetSessionId
              ? html`<sl-badge variant="neutral" pill>Starting</sl-badge>`
              : message.state === 'sending'
                ? html`<sl-badge variant="neutral" pill>Sending</sl-badge>`
                : nothing
          }
          ${
            message.deliveryMessage && message.state === 'sent'
              ? html`<span class="queue-chip">${message.deliveryMessage}</span>`
              : nothing
          }
          ${
            message.state === 'failed'
              ? html`<sl-badge variant="danger" pill>Not sent</sl-badge>`
              : nothing
          }
          ${
            message.state === 'waiting'
              ? html`<sl-badge
                  variant="neutral"
                  pill
                  data-testid="pending-note-state"
                  >Delivers at the agent’s next step</sl-badge
                >`
              : nothing
          }
          ${
            message.state === 'read'
              ? html`<span
                  data-testid="pending-note-state"
                  title=${message.readAt || ''}
                  >Read at ${message.readPoint || 'model call'}
                  ${message.readAt ? this.formatTime(message.readAt) : ''}</span
                >`
              : nothing
          }
        </div>
        <pre class="bubble-text">${message.text}</pre>
        ${
          message.state === 'waiting' && message.stale
            ? html`<div class="pending-error" data-testid="pending-note-stale">
                Not read yet after 10 minutes. The session is idle: it reads
                this with the next prompt typed in its terminal.
              </div>`
            : nothing
        }
        ${
          message.state === 'failed'
            ? html`
                <div class="pending-error">
                  <span>${message.error || 'Failed to send.'}</span>
                  <button
                    class="inline-toggle"
                    type="button"
                    data-testid="pending-retry"
                    @click=${() =>
                      this.dispatchEvent(
                        new CustomEvent(TALK_RETRY_EVENT, {
                          detail: { id: message.id },
                          bubbles: true,
                          composed: true,
                        })
                      )}
                  >
                    Retry
                  </button>
                </div>
              `
            : nothing
        }
      </div>
    `;
  }

  private renderLiveRegion() {
    return html`<div class="live-region" aria-live="polite" role="status">
      ${this.liveAnnouncement}
    </div>`;
  }

  private renderJumpPill() {
    if (!this.scrollable || this.atBottom) return nothing;
    return html`
      <sl-button
        class="jump-latest"
        size="small"
        variant="neutral"
        data-testid="jump-latest"
        @click=${() => this.scrollToLatest()}
      >
        <sl-icon slot="prefix" name="arrow-down"></sl-icon>
        Jump to latest
      </sl-button>
    `;
  }

  private renderLiveActivity() {
    // The shared controller already paints this line while it is mounted.
    if (this.liveEnabled || this.hideLiveActivity || !this.liveState)
      return nothing;
    return html`<session-live-activity
      .turn=${this.turn}
      .state=${this.liveState}
      .now=${this.now || Date.now()}
      .inlineApprovals=${true}
    ></session-live-activity>`;
  }

  render() {
    return html`${this.renderActivity()}${this.renderContent()}`;
  }

  private renderContent() {
    if (this.loading && !this.events.length && !this.activity.length) {
      return html`
        <div class="loading">
          <sl-spinner></sl-spinner>
          <div>Loading conversation…</div>
        </div>
      `;
    }

    const { stats } = this.conversation;
    const items = this.displayItems;
    const turns = this.sessionTurns;
    if (
      !items.length &&
      !this.pending.length &&
      !this.liveReply &&
      !this.workingStatus &&
      !this.threadIntro
    ) {
      return html`${this.renderLiveRegion()} ${this.renderLiveActivity()}
        <div class="empty">${this.emptyText}</div>`;
    }

    return html`
      ${this.renderLiveRegion()}${this.renderJumpPill()}
      ${this.renderLiveActivity()}
      <div class="thread">
        <div class="thread-content">
          ${
            this.threadIntro
              ? html`<div class="thread-intro" data-testid="thread-intro">
                  ${this.threadIntro}
                </div>`
              : nothing
          }
          ${
            this.hasMoreEvents
              ? html`
                  <button
                    type="button"
                    class="load-earlier"
                    data-testid="load-earlier"
                    ?disabled=${this.loadingMoreEvents}
                    @click=${() => this.requestEarlierEvents()}
                  >
                    ${
                      this.loadingMoreEvents
                        ? 'Loading earlier conversation…'
                        : 'Load earlier conversation'
                    }
                  </button>
                `
              : nothing
          }
          ${
            stats.eventsWithoutRawBody > 0
              ? html`
                  <div class="coverage-note" role="note">
                    Message structure was unavailable for
                    ${stats.eventsWithoutRawBody} of ${stats.totalEvents}
                    requests, so some tool results may appear as user prompts
                    there.
                  </div>
                `
              : nothing
          }
          ${
            stats.eventsWithPartialToolResults > 0
              ? html`
                  <div class="coverage-note" role="note">
                    ${stats.eventsWithPartialToolResults} of
                    ${stats.totalEvents} requests carried tool results with no
                    extractable text, so some of those may appear as user
                    prompts.
                  </div>
                `
              : nothing
          }
          ${
            stats.toolActivityTruncated
              ? html`
                  <div
                    class="coverage-note"
                    role="note"
                    data-testid="tool-activity-truncated"
                  >
                    Some tool calls were omitted because the captured tool
                    history was truncated.
                  </div>
                `
              : nothing
          }
          ${
            this.artifactKindFilter
              ? html`<div class="artifact-filter-note" role="status">
                  Showing only artifact rows of this kind. Remove the filter
                  chip in the header to see the whole conversation.
                </div>`
              : nothing
          }
          ${
            this.artifactKindFilter
              ? repeat(
                  items.filter((item) => this.passesArtifactFilter(item)),
                  (item) => item.key,
                  (item) => this.renderItem(item)
                )
              : html`${this.renderSessionContext(turns.context)}
                ${repeat(
                  turns.turns,
                  (turn) => turn.key,
                  (turn) => this.renderTurn(turn)
                )}`
          }
          ${repeat(
            this.pending,
            (message) => message.id,
            (message) => this.renderPending(message)
          )}
          ${this.renderLiveReply()}
        </div>
      </div>
    `;
  }
}
