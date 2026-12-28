/**
 * Live, the session case's transcript.
 *
 * Reads a bounded window of turn summaries (50 at a time) from the session
 * reader, never the whole history: the latest window on entry, or the window
 * around a requested turn. Earlier turns load on request with the reader's
 * position kept. New turns arrive through watermark deltas while the page is
 * visible; a reset refetches the window.
 *
 * At most MAX_MOUNTED_TURNS stay mounted. Paging past the cap drops the far
 * end and keeps a cursor to it, so every turn stays reachable: "Earlier
 * turns" and "Later turns" reload what was dropped, and "Jump to latest"
 * rereads the latest window when the newest turns are not mounted.
 *
 * A hosted thread (`conversationId`) reads the same window from its
 * conversation; its cursors are turn numbers instead of event ids.
 *
 * Following (see FollowLatest): at the bottom the transcript follows new
 * turns. Scrolling up or focusing an older turn pauses it. New turns then only
 * raise the unread count, and "Jump to latest" (or reaching the bottom)
 * resumes. Arrivals never
 * move the reader or take focus; completed replies are announced politely.
 */
import { visibleLine, visibleText } from '../utils/visible-text';
import {
  getAccountRuntimeSessionActivityTimeline,
  getRuntimeSessionGatewayEventDetail,
  getRuntimeSessionGatewayEvents,
} from '../api';
import { getGatewayEventPreviewMessages } from '../utils/session-observer';
import {
  argumentLine,
  sessionTools,
  type SessionTool,
} from '../utils/session-live';
import { agentText } from '../utils/agent-text';
import { agentMarkdownCss } from '../utils/markdown';
import './session-tool-card';
import { formatEstimate } from '../work-case-api';
import {
  EventDetails,
  TOOL_DETAIL_REQUESTED,
  eventsWithShortenedTool,
  hasTruncationMarker,
  withFullContent,
} from '../utils/event-details';
import type { FlowGatewayEvent, RuntimeSessionActivityItem } from '../types';
import { parseUTCDate } from '../utils/date';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import consoleStyles from '../styles/console-styles.css?inline';
import { currentConsoleSession } from '../console-session';
import { FollowLatest, jumpToLatestLabel } from '../controllers/follow-latest';
import {
  readSessionTurns,
  SessionReadError,
  type ReaderTurn,
  type TurnPosition,
  type TurnTarget,
  type TurnWindow,
} from '../session-reader-api';

/** How often a visible transcript asks for changed turns. */
export const LIVE_POLL_MS = 4000;

/** Turns kept mounted; older ones are dropped and reload on request. */
export const MAX_MOUNTED_TURNS = 200;

/** Turns whose call arguments one read covers, as many as a window holds. */
const ARGUMENT_TURNS = 50;

const DECISION_LABEL: Record<ReaderTurn['tools'][number]['decision'], string> =
  {
    allowed: 'Allowed',
    held: 'Held',
    denied: 'Denied',
    // Held and pending calls carry their own state: this one was never held.
    unknown: 'No rule held this call',
  };

/** Decision chip; literal variants keep the chip palette reviewable. */
function decisionChip(decision: ReaderTurn['tools'][number]['decision']) {
  const label = DECISION_LABEL[decision];
  if (decision === 'allowed')
    return html`<sl-badge pill variant="success">${label}</sl-badge>`;
  if (decision === 'held')
    return html`<sl-badge pill variant="warning">${label}</sl-badge>`;
  return html`<sl-badge pill variant="neutral">${label}</sl-badge>`;
}

/** "10:24:01 · example-model · 46 tokens", naming what is missing. */
export function turnFacts(turn: ReaderTurn, hideCost = false): string {
  const time = new Date(turn.timestamp).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
  let metered = Number.isFinite(turn.total_tokens)
    ? turn.total_tokens!.toLocaleString() + ' tokens'
    : 'Not metered';
  if (!hideCost) {
    // Coverage is known only from the reply's own requests. A zero of a reply
    // whose requests could not all be matched is no price, so it is not shown.
    const covered = turn.covered_requests ?? 0;
    const others = (turn.request_count ?? 0) - covered;
    if (covered && !turn.estimated_cost && !turn.unpriced_requests)
      metered += others
        ? ` · ${covered} of ${turn.request_count} requests covered by subscription`
        : ' · Covered by subscription';
    else if (turn.covered_requests === null && turn.estimated_cost === 0)
      metered += ' · Cost not known';
    else if (turn.currency === 'MIXED') metered = 'Multiple currencies';
    else if (
      turn.estimated_cost != null &&
      Number.isFinite(turn.estimated_cost)
    ) {
      metered =
        'est. ' +
        (turn.currency && turn.currency !== 'USD'
          ? formatEstimate(turn.estimated_cost, turn.currency)
          : '$' + turn.estimated_cost.toFixed(4));
      if (turn.unpriced_requests) metered += ' (partial)';
      if (covered) metered += ', plus subscription';
    } else if (turn.unpriced_requests) metered += ' · Price unknown';
  }
  return [time, turn.model || 'Model not reported', metered].join(' · ');
}

/** The reader's cursor for a turn: its number in a thread, else its id. */
export function turnCursor(turn: ReaderTurn, hosted: boolean): string {
  return hosted && turn.turn !== null ? String(turn.turn) : turn.id;
}

/** Merge a delta into the window by id, keeping time order. */
export function mergeTurns(
  current: readonly ReaderTurn[],
  changed: readonly ReaderTurn[]
): { turns: ReaderTurn[]; added: number } {
  const byId = new Map(current.map((turn) => [turn.id, turn]));
  let added = 0;
  for (const turn of changed) {
    if (!byId.has(turn.id)) added++;
    byId.set(turn.id, turn);
  }
  const turns = [...byId.values()].sort(
    (a, b) =>
      Date.parse(a.timestamp) - Date.parse(b.timestamp) ||
      a.id.localeCompare(b.id)
  );
  return { turns, added };
}

interface Recording {
  replies: Map<string, { at: number; text: string }>;
  tools: Map<string, SessionTool>;
  lastEventId: string | null;
}

/** What was recorded about a call: its row, and the audit log's values. */
interface CallFacts {
  /** Argument names; empty for a call without any, null when unrecorded. */
  names: string | null;
  /** Result or error text. Never the arguments. */
  note: string;
  /** The values, masked as the audit log shows them. */
  values: Record<string, unknown> | null;
  state: RuntimeSessionActivityItem['arguments_state'];
  auditEventId: string | null;
}

/** Why a reader sees the names of a call's arguments and not the values. */
const NO_VALUES: Record<string, string> = {
  withheld: 'You need permission to view the audit log to see their values.',
  names_only: 'A rule keeps only the names, also in the audit log.',
  absent: 'The audit log has no values for this call.',
};
/** The audit log is written after the call, so a new call can lack its row. */
const AUDIT_SETTLES_MS = 60_000;

/**
 * The row holds the names and sizes of a call's arguments. The values come
 * from the audit log, for people who may view it. The sizes are left out:
 * beside a name they would read as values.
 */
function callFacts(item: RuntimeSessionActivityItem): CallFacts {
  const sizes = item.metadata?.arguments_summary;
  let names: string | null = null;
  if (sizes && typeof sizes === 'object' && !Array.isArray(sizes)) {
    const { '...': more, ...known } = sizes as Record<string, unknown>;
    names =
      Object.keys(known).join(', ') +
      (Number(more) > 0 ? ` and ${Number(more)} more` : '');
  }
  return {
    names,
    note: item.summary?.trim() ?? '',
    values: item.arguments ?? null,
    state: item.arguments_state,
    auditEventId: item.audit_event_id ?? null,
  };
}

/** One argument as text: a command keeps its lines, the rest reads as JSON. */
const argumentText = (value: unknown): string =>
  typeof value === 'string' ? value : (JSON.stringify(value, null, 2) ?? '');

@customElement('session-live-transcript')
export class SessionLiveTranscript extends LitElement {
  /** Runtime session id whose turns are read. */
  @property() sessionId = '';
  @property({ type: Boolean }) hideCost = false;
  @state() private windowWithheld = true;

  // A delta or another page may narrow access to the entire mounted window.
  private checkWindow(window: TurnWindow): void {
    if (window.cost_withheld !== false) this.windowWithheld = true;
    if (window.cost_withheld === true)
      this.dispatchEvent(new CustomEvent('session-cost-withheld'));
  }
  /** Hosted thread whose turns are read, when there is no runtime session. */
  @property() conversationId = '';
  /** Open around this turn instead of at the latest reply. */
  @property() turnId: string | null = null;
  @property() agentName = '';
  @property({ type: Boolean }) ended = false;
  /** The case asks for Requests granularity; the transcript offers it. */
  @property({ type: Boolean }) requests = false;

  @state() private recordings = new Map<string, Recording>();
  /** Events read for the mounted turns, with the turn each belongs to. */
  private recorded = new Map<
    string,
    { event: FlowGatewayEvent; turnId: string }
  >();
  private readonly details = new EventDetails(
    this,
    (eventId) => getRuntimeSessionGatewayEventDetail(this.sessionId, eventId),
    () => this.buildRecordings()
  );
  private recordingRevision = 0;
  @state() private turns: ReaderTurn[] = [];
  @state() private total = 0;
  @state() private loading = true;
  @state() private failed = false;
  @state() private missingTurn = false;
  private readonly follow = new FollowLatest(this, {
    container: () => this.scroller,
    canResume: () => !this.nextAfter,
    onResume: () => (this.unread = 0),
  });
  @state() private unread = 0;
  @state() private nextBefore: string | null = null;
  /** Newer turns were dropped (or never read): the cursor past the last. */
  @state() private nextAfter: string | null = null;
  @state() private loadingLater = false;
  @state() private loadingEarlier = false;
  @state() private announcement = '';

  private watermark = 0;
  private timer: number | null = null;
  private reads: AbortController | null = null;
  private generation = 0;
  private readonly onVisibility = (): void => {
    if (document.visibilityState === 'visible') this.poll();
    else this.stopPolling();
  };

  static styles = [
    unsafeCSS(consoleStyles),
    unsafeCSS(agentMarkdownCss),
    css`
      :host {
        display: block;
        min-width: 0;
      }
      .bar {
        display: flex;
        align-items: center;
        gap: 12px;
        padding: 8px 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        border-bottom: var(--console-card-border);
      }
      .bar .grow {
        flex: 1;
      }
      .bar button,
      .jump {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: none;
        cursor: pointer;
        min-height: 32px;
        padding: 0 4px;
      }
      .scroller {
        /* ConversationRoom measures what the page leaves above its box. */
        max-height: var(--session-room, calc(100dvh - 360px));
        min-height: min(240px, var(--session-room, 240px));
        overflow-y: auto;
        overscroll-behavior: contain;
        position: relative;
      }
      .scroller.none {
        min-height: 0;
      }
      ol {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      li.row {
        padding: 12px 0;
        border-bottom: var(--console-card-border);
      }
      li.row:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: -2px;
      }
      .head {
        display: flex;
        align-items: baseline;
        gap: 8px;
        flex-wrap: wrap;
      }
      .who {
        font-weight: 600;
      }
      .facts {
        margin-left: auto;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        white-space: nowrap;
      }
      .text {
        margin: 4px 0 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .reply {
        margin: 4px 0 0;
        overflow-wrap: anywhere;
      }
      .missing {
        color: var(--console-meta-color);
        font-style: italic;
      }
      .tool {
        display: flex;
        align-items: center;
        gap: 8px;
        margin-top: 6px;
      }
      .tool details {
        flex: 1;
        min-width: 0;
      }
      .tool summary {
        cursor: pointer;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .tool code,
      .tool pre {
        font-family: var(--sl-font-mono);
        font-size: var(--console-text-meta);
      }
      .tool summary code {
        margin-inline-start: var(--sl-spacing-x-small);
        color: var(--console-meta-color);
      }
      .tool details[open] summary code {
        display: none;
      }
      .tool pre {
        margin: var(--sl-spacing-x-small) 0;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        max-height: 22rem;
        overflow: auto;
        overflow-wrap: anywhere;
        white-space: pre-wrap;
        background: var(--console-page);
      }
      .tool details p {
        margin: var(--sl-spacing-2x-small) 0;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .tool sl-badge {
        flex: none;
      }
      .tool session-tool-card {
        flex: 1;
        min-width: 0;
      }
      .tool sl-icon {
        color: var(--console-meta-color);
      }
      .jump {
        position: sticky;
        bottom: 8px;
        margin-left: auto;
        display: block;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: 999px;
        padding: 4px 12px;
      }
      .later {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: none;
        cursor: pointer;
        min-height: 32px;
        padding: 8px 0;
      }
      .notice {
        padding: 16px 0;
        color: var(--console-meta-color);
      }
      .skeleton {
        height: 44px;
        margin: 12px 0;
        border-radius: 6px;
        background: var(--console-skeleton, rgba(127, 127, 127, 0.12));
      }
      .sr {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
      }
      @media (max-width: 767px) {
        .facts {
          margin-left: 0;
          width: 100%;
          white-space: normal;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .bar button,
        .later,
        .jump {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener(TOOL_DETAIL_REQUESTED, this.openTool);
    document.addEventListener('visibilitychange', this.onVisibility);
    if (this.hasUpdated) void this.load();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.removeEventListener(TOOL_DETAIL_REQUESTED, this.openTool);
    document.removeEventListener('visibilitychange', this.onVisibility);
    this.stopPolling();
    this.windowWithheld = true;
    ++this.generation;
    this.reads?.abort();
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    if (
      changed.has('sessionId') ||
      changed.has('conversationId') ||
      changed.has('turnId')
    )
      void this.load();
    else if (changed.has('ended')) this.poll();
  }

  /** Whether the transcript stays at its newest turn. */
  get following(): boolean {
    return this.follow.following;
  }

  /** The box that scrolls, for the page that gives it its height. */
  get box(): HTMLElement | null {
    return this.scroller;
  }

  private get scroller(): HTMLElement | null {
    return this.renderRoot.querySelector('.scroller');
  }

  private get hosted(): boolean {
    return !this.sessionId && !!this.conversationId;
  }

  private get key(): string {
    return this.sessionId || 'thread-' + this.conversationId;
  }

  private target(): TurnTarget {
    return this.hosted
      ? { conversation_id: this.conversationId }
      : { runtime_session_id: this.sessionId };
  }

  private cursor(turn: ReaderTurn): string {
    return turnCursor(turn, this.hosted);
  }

  /** The window on entry: cached first, then the server's answer. */
  private async load(): Promise<void> {
    if (!this.sessionId && !this.conversationId) return;
    this.stopPolling();
    this.recordings = new Map();
    this.recorded.clear();
    this.details.clear();
    this.reads?.abort();
    const reads = new AbortController();
    this.reads = reads;
    const generation = ++this.generation;
    // A read this load supersedes never lands: ask for its calls again.
    this.argumentsRead.clear();
    this.windowWithheld = true;
    this.failed = false;
    if (this.turnId) this.missingTurn = false;
    const position: TurnPosition | undefined = this.turnId
      ? { around: this.turnId }
      : undefined;
    const cache = currentConsoleSession()?.cache;
    const read = (signal: AbortSignal) =>
      readSessionTurns(this.target(), position, signal);
    let refresh: Promise<TurnWindow>;
    if (cache && !cache.disposed && !position) {
      const hit = cache.read<TurnWindow>(
        { resource: 'session.turns', filters: { id: this.key } },
        read,
        reads.signal
      );
      if (hit.hit) this.apply(hit.hit.value, true);
      refresh = hit.refresh;
    } else refresh = read(reads.signal);
    try {
      const window = await refresh;
      if (generation !== this.generation) return;
      this.windowWithheld = false;
      this.checkWindow(window);
      this.apply(window, true);
      void this.loadRecordings(this.turnId);
    } catch (error) {
      if (generation !== this.generation || reads.signal.aborted) return;
      if (
        error instanceof SessionReadError &&
        error.status === 404 &&
        position
      ) {
        // A missing turn opens at the latest reply and says so.
        this.missingTurn = true;
        this.turnId = null;
        return;
      }
      this.failed = true;
      this.loading = false;
    }
  }

  private apply(window: TurnWindow, replace: boolean): void {
    this.turns = window.items.slice(-MAX_MOUNTED_TURNS);
    this.total = window.total;
    this.watermark = window.watermark;
    this.nextBefore = window.next_before;
    this.nextAfter = window.next_after;
    if (window.items.length > MAX_MOUNTED_TURNS)
      this.nextBefore = this.cursor(this.turns[0]!);
    this.loading = false;
    if (replace && (this.turnId || this.nextAfter)) this.follow.pause();
    const reveal = this.turnId;
    if (reveal)
      void this.updateComplete.then(() =>
        this.follow.move(() => this.revealTurn(reveal))
      );
    this.poll();
  }

  private revealTurn(id: string): void {
    const row = this.renderRoot.querySelector<HTMLElement>(
      `li[data-turn="${CSS.escape(id)}"]`
    );
    row?.scrollIntoView({ block: 'center' });
  }

  private poll(): void {
    this.stopPolling();
    if (
      this.ended ||
      document.visibilityState !== 'visible' ||
      (!this.sessionId && !this.conversationId)
    )
      return;
    this.timer = window.setTimeout(() => void this.delta(), LIVE_POLL_MS);
  }

  private stopPolling(): void {
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.timer = null;
  }

  /** Changed turns since the watermark; a reset refetches the window. */
  public async delta(): Promise<void> {
    const generation = this.generation;
    try {
      const window = await readSessionTurns(this.target(), {
        changed_since: this.watermark,
      });
      if (generation !== this.generation) return;
      this.checkWindow(window);
      if (window.reset) {
        currentConsoleSession()?.cache.invalidate('session.turns');
        await this.load();
        return;
      }
      this.watermark = window.watermark;
      this.total = window.total;
      if (window.items.length) {
        this.arrive(window.items);
        // The page around it shows counts, cost and time of the same turns.
        this.dispatchEvent(new CustomEvent('session-turns-changed'));
        if (!this.nextAfter) void this.loadRecordings(null);
      }
    } catch (error) {
      if (
        generation === this.generation &&
        error instanceof SessionReadError &&
        [401, 403, 404].includes(error.status)
      ) {
        this.windowWithheld = true;
        this.dispatchEvent(new CustomEvent('session-cost-withheld'));
      }
      // Keep the reading position while waiting for the next visible tick.
    }
    if (generation === this.generation) this.poll();
  }

  /** New and updated turns: patch in place, never move the reader. */
  public arrive(items: readonly ReaderTurn[]): void {
    if (this.nextAfter) {
      // The newest turns are not mounted: patch what is, count the rest.
      // Appending past the gap would hide the turns in between.
      const mounted = new Set(this.turns.map((turn) => turn.id));
      const known = items.filter((turn) => mounted.has(turn.id));
      if (known.length) this.turns = mergeTurns(this.turns, known).turns;
      this.unread += items.length - known.length;
      return;
    }
    const { turns, added } = mergeTurns(this.turns, items);
    this.turns = turns.slice(-MAX_MOUNTED_TURNS);
    if (turns.length > MAX_MOUNTED_TURNS)
      // The oldest mounted turns were dropped: Earlier turns reloads them.
      this.nextBefore = this.cursor(this.turns[0]!);
    const replies = items.filter((turn) => turn.answer).length;
    if (replies)
      this.announcement =
        replies === 1 ? 'A reply arrived.' : replies + ' replies arrived.';
    if (!this.follow.following) this.unread += added;
  }

  private async earlier(): Promise<void> {
    if (!this.nextBefore || this.loadingEarlier) return;
    const generation = this.generation;
    this.loadingEarlier = true;
    const scroller = this.scroller;
    const before = scroller ? scroller.scrollHeight - scroller.scrollTop : 0;
    try {
      const window = await readSessionTurns(this.target(), {
        before: this.nextBefore,
      });
      if (generation !== this.generation) return;
      this.checkWindow(window);
      const { turns } = mergeTurns(this.turns, window.items);
      // Keep the oldest page the reader asked for; drop the newest instead,
      // and remember where they start so Later turns can bring them back.
      this.turns = turns.slice(0, MAX_MOUNTED_TURNS);
      void this.loadRecordings(window.items[0]?.id ?? null);
      if (turns.length > MAX_MOUNTED_TURNS) {
        this.nextAfter = this.cursor(this.turns[this.turns.length - 1]!);
        this.follow.pause();
      }
      this.nextBefore = window.next_before;
      await this.updateComplete;
      // Compensate the prepended height so the reader stays where they were.
      if (scroller)
        this.follow.move(() => {
          scroller.scrollTop = scroller.scrollHeight - before;
        });
    } catch {
      if (generation === this.generation) this.failed = true;
    } finally {
      this.loadingEarlier = false;
    }
  }

  /** Read the turns after the last mounted one, dropping the oldest. */
  private async later(): Promise<void> {
    if (!this.nextAfter || this.loadingLater) return;
    this.loadingLater = true;
    const generation = this.generation;
    try {
      const window = await readSessionTurns(this.target(), {
        after: this.nextAfter,
      });
      if (generation !== this.generation) return;
      this.checkWindow(window);
      const { turns } = mergeTurns(this.turns, window.items);
      this.turns = turns.slice(-MAX_MOUNTED_TURNS);
      void this.loadRecordings(
        window.items[window.items.length - 1]?.id ?? null
      );
      if (turns.length > MAX_MOUNTED_TURNS)
        this.nextBefore = this.cursor(this.turns[0]!);
      this.nextAfter = window.next_after;
      if (!this.nextAfter) this.unread = 0;
    } catch {
      if (generation === this.generation) this.failed = true;
    } finally {
      this.loadingLater = false;
    }
  }

  /** Resume following at the latest reply. */
  public jumpToLatest(): void {
    this.follow.resume();
    this.unread = 0;
    if (this.turnId) {
      this.turnId = null;
      return;
    }
    if (this.nextAfter) {
      // The latest turns are not mounted: read the latest window again.
      this.nextAfter = null;
      void this.load();
    }
  }

  private onKey(event: KeyboardEvent): void {
    if (event.key === 'End' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      this.jumpToLatest();
    }
  }

  /** What was recorded about each call, by its activity id. */
  @state() private callFacts: ReadonlyMap<string, CallFacts> = new Map();
  /** Calls whose arguments were read already, recorded or not. */
  private argumentsRead = new Set<string>();

  /**
   * Turns carry decisions only. The arguments come from the session's
   * activity, which the server filters for this reader, once per call.
   *
   * One page may not reach every shown call. The next one is centred on a call
   * that is still open, so each page settles at least one of them.
   */
  private async loadArguments(around: string | null): Promise<void> {
    const open = new Set(
      this.turns
        .flatMap((turn) => turn.tools)
        .map((tool) => tool.id)
        .filter((id) => !this.argumentsRead.has(id))
    );
    if (!open.size) return;
    const generation = this.generation;
    for (const id of open) this.argumentsRead.add(id);
    try {
      let target = around;
      let sought: string | undefined;
      do {
        const { items } = await getAccountRuntimeSessionActivityTimeline(
          this.sessionId,
          { limit: ARGUMENT_TURNS, around: target, arguments: true }
        );
        if (generation !== this.generation) return;
        const next = new Map(this.callFacts);
        for (const item of items) {
          if (item.activity_type !== 'tool_call' || !item.activity_id) continue;
          open.delete(item.activity_id);
          next.set(item.activity_id, callFacts(item));
          if (
            item.arguments_state === 'absent' &&
            Date.now() - parseUTCDate(item.timestamp).getTime() <
              AUDIT_SETTLES_MS
          )
            this.argumentsRead.delete(item.activity_id);
          else this.argumentsRead.add(item.activity_id);
        }
        this.callFacts = next;
        // A page centred on a call that lacks it: the record has no such call.
        if (sought && open.has(sought)) return;
        // The newest first: that is where a reader starts.
        sought = [...open].pop();
        target = sought ?? null;
      } while (sought);
    } catch {
      // The transcript stays readable; the next read may try these again.
      if (generation === this.generation)
        for (const id of open) this.argumentsRead.delete(id);
    }
  }

  /** What the call was asked to do, or why that cannot be shown. */
  private renderArguments(facts: CallFacts | undefined): unknown {
    const event = facts?.auditEventId
      ? html`<a
          href=${'/console/audit?event=' + encodeURIComponent(facts.auditEventId)}
          >Open audit event</a
        >`
      : nothing;
    if (facts?.values)
      return html`${Object.entries(facts.values).map(
          ([name, value]) =>
            html`<p>${visibleLine(name)}</p>
              <pre>${visibleText(argumentText(value))}</pre>`
        )}
        <p>
          ${facts.state === 'cut' ? 'Shown in part. The audit event has the rest. ' : ''}${event}
        </p>`;
    if (facts?.names)
      return html`<p>
        Arguments: <code>${visibleLine(facts.names)}</code>.
        ${NO_VALUES[facts.state ?? ''] ?? 'Their values are not kept in this record.'}
        ${event}
      </p>`;
    return html`<p>
      ${facts?.names === '' ? 'Called without arguments.' : 'Arguments were not recorded.'}
    </p>`;
  }

  /** Read the same capture-policy-filtered delta page as Replay. */
  private async loadRecordings(around: string | null): Promise<void> {
    if (!this.sessionId || !this.turns.some((t) => !t.answer || t.tools.length))
      return;
    void this.loadArguments(around);
    const generation = this.generation;
    const revision = ++this.recordingRevision;
    try {
      const { logs, cost_withheld } = await getRuntimeSessionGatewayEvents(
        this.sessionId,
        {
          limit: 50,
          history: 'delta',
          historyWindow: 40,
          // A prompt can precede the final response by hundreds of calls.
          around:
            this.turns.find((t) => t.id === around)?.last_gateway_id ?? around,
          signal: this.reads?.signal,
        }
      );
      if (generation !== this.generation || revision !== this.recordingRevision)
        return;
      if (cost_withheld) {
        this.windowWithheld = true;
        this.dispatchEvent(new CustomEvent('session-cost-withheld'));
      }
      if (!logs?.length) return;
      const turns = [...this.turns].reverse();
      const turnAt = (timestamp: string | null): ReaderTurn | undefined => {
        if (!timestamp) return;
        const turn = turns.find(
          (t) => Date.parse(t.timestamp) <= Date.parse(timestamp)
        );
        if (
          !turn ||
          (turn.next_timestamp &&
            Date.parse(timestamp) >= Date.parse(turn.next_timestamp))
        )
          return;
        if (this.nextAfter && !turn.next_timestamp && turn === turns[0]) return;
        return turn;
      };
      for (const event of logs) {
        const turn = turnAt(event.timestamp);
        if (turn) this.recorded.set(event.id, { event, turnId: turn.id });
      }
      this.buildRecordings();
    } catch {
      // The authorized transcript remains readable without gateway history.
    }
  }

  /** Replies and tools of the mounted turns, from the events read so far. */
  private buildRecordings(): void {
    const mounted = new Map(this.turns.map((turn) => [turn.id, turn]));
    for (const [id, { turnId }] of this.recorded)
      if (!mounted.has(turnId)) this.recorded.delete(id);
    const recordings = new Map<string, Recording>();
    const turnOf = new Map<string, string>();
    const events = withFullContent(
      [...this.recorded.values()].map(({ event }) => event),
      this.details.byId
    );
    const shortened: string[] = [];
    for (const event of events) {
      const turnId = this.recorded.get(event.id)!.turnId;
      const turn = mounted.get(turnId)!;
      const recording = recordings.get(turnId) ?? {
        replies: new Map(),
        tools: new Map(),
        lastEventId: null,
      };
      recordings.set(turnId, recording);
      if (event.id === turn.last_gateway_id) recording.lastEventId = event.id;
      if (!event.timestamp) continue;
      turnOf.set(event.timestamp, turnId);
      const text = getGatewayEventPreviewMessages(event)
        .filter(
          (message) =>
            message.role === 'assistant' &&
            message.source !== 'request' &&
            !message.redacted &&
            message.text
        )
        .map((message) => message.text)
        .join('\n\n');
      if (!text) continue;
      recording.replies.set(event.id, {
        at: Date.parse(event.timestamp),
        text,
      });
      // This reply is shown whole, without a control to open it.
      if (!turn.answer && hasTruncationMarker(text)) shortened.push(event.id);
    }
    for (const tool of sessionTools(events)) {
      const turnId = tool.timestamp && turnOf.get(tool.timestamp);
      if (turnId) recordings.get(turnId)?.tools.set(tool.id, tool);
    }
    this.recordings = recordings;
    for (const id of shortened) void this.details.load(id);
  }

  private readonly openTool = (event: Event): void => {
    const { callId } = (event as CustomEvent<{ callId: string }>).detail;
    const events = [...this.recorded.values()].map(({ event }) => event);
    for (const id of eventsWithShortenedTool(events, callId))
      void this.details.load(id);
  };

  private renderTurn(turn: ReaderTurn): unknown {
    const recording = this.recordings.get(turn.id);
    const answer =
      turn.answer ||
      [...(recording?.replies.values() ?? [])]
        .sort((a, b) => a.at - b.at)
        .map((reply) => reply.text)
        .join('\n\n');
    const tools = [...(recording?.tools.values() ?? [])];
    const unread =
      !turn.answer &&
      this.sessionId &&
      (turn.last_gateway_id
        ? recording?.lastEventId !== turn.last_gateway_id
        : !answer && !recording && turn.model);
    const prompted = turn.prompt !== null || turn.prompt_missing;
    const facts = html`<span class="facts"
      >${turnFacts(turn, this.hideCost || this.windowWithheld)}</span
    >`;
    return html`<li
      class="row"
      data-turn=${turn.id}
      tabindex="-1"
      @focusin=${() => this.follow.pause()}
    >
      ${
        prompted
          ? html`<div class="head">
                <span class="who">Prompt</span>
                ${facts}
              </div>
              ${turn.prompt !== null ? html`<p class="text">${turn.prompt}</p>` : html`<p class="text missing">No prompt text was recorded for this turn.</p>`}`
          : nothing
      }
      ${turn.tools.map((tool) => {
        // Policy markers lack a gateway call id. Never pair repeated calls by order.
        const unique =
          turn.tools.filter((t) => t.name === tool.name).length === 1 &&
          tools.filter((t) => t.name === tool.name).length === 1;
        const index = unique
          ? tools.findIndex((t) => t.name === tool.name)
          : -1;
        const capture = index < 0 ? null : tools.splice(index, 1)[0];
        const facts = this.callFacts.get(tool.id);
        const line = facts?.values ? argumentLine(facts.values) : facts?.names;
        return html`<div class="tool">
          ${
            capture
              ? html`<session-tool-card .tool=${capture}></session-tool-card>`
              : html`<details>
                  <summary>
                    ${tool.name ?? 'Tool call'}
                    ${line ? html`<code>${line}</code>` : nothing}
                  </summary>
                  ${this.renderArguments(facts)}
                  ${facts?.note ? html`<p>Recorded summary: ${facts.note}</p>` : nothing}
                  <p>No result is linked to this call.</p>
                  <button @click=${() => void this.loadRecordings(tool.id)}>
                    Check recording
                  </button>
                </details>`
          }
          ${decisionChip(tool.decision)}
        </div>`;
      })}
      ${tools.map((tool) => html`<session-tool-card .tool=${tool}></session-tool-card>`)}
      ${
        turn.tool_count > turn.tools.length
          ? html`<p class="text missing">
              ${turn.tool_count - turn.tools.length} more tool calls in Requests
            </p>`
          : nothing
      }
      ${unread ? html`<button @click=${() => void this.loadRecordings(turn.id)}>Load recorded reply</button>` : nothing}
      ${
        answer
          ? html`<div class="head" style="margin-top:6px">
                <span class="who">${this.agentName || 'Agent'}</span>
                ${prompted ? nothing : facts}
              </div>
              ${agentText(answer + (turn.truncated ? '…' : ''), 'reply')}`
          : prompted || turn.tool_count || recording?.tools.size
            ? nothing
            : html`<div class="head">
                  <span class="who">${this.agentName || 'Agent'}</span>
                  ${facts}
                </div>
                ${unread ? nothing : html`<p class="text missing">${this.ended || turn.next_timestamp ? 'No text was recorded for this turn.' : 'Nothing is recorded for this turn yet.'}</p>`}`
      }
    </li>`;
  }

  render(): unknown {
    const count = this.total === 1 ? '1 turn' : this.total + ' turns';
    return html`<div class="bar" @keydown=${this.onKey}>
        <span class="grow">${this.loading || !this.total ? '' : count}</span>
        ${
          this.ended
            ? nothing
            : html`<span data-testid="follow-state"
                >${this.follow.following ? 'Following live' : 'Paused'}</span
              >`
        }
        ${
          this.nextBefore
            ? html`<button
                type="button"
                data-testid="earlier-turns"
                ?disabled=${this.loadingEarlier}
                @click=${() => void this.earlier()}
              >
                Earlier turns
              </button>`
            : nothing
        }
        ${
          this.ended
            ? nothing
            : html`<button
                type="button"
                data-testid="follow-toggle"
                aria-pressed=${String(!this.follow.following)}
                @click=${() =>
                  this.follow.following
                    ? this.follow.pause()
                    : this.jumpToLatest()}
              >
                ${this.follow.following ? 'Pause follow' : 'Follow live'}
              </button>`
        }
        <slot name="tools"></slot>
      </div>
      ${
        this.missingTurn
          ? html`<p class="notice" role="status">
              That turn is no longer retained. Showing the latest reply.
            </p>`
          : nothing
      }
      <div
        class=${!this.loading && !this.turns.length && this.ended ? 'scroller none' : 'scroller'}
        tabindex="0"
        role="log"
        aria-label="Transcript"
        aria-busy=${String(this.loading)}
        @keydown=${this.onKey}
      >
        <div data-follow-content>
          ${
            this.loading && !this.turns.length
              ? [0, 1, 2, 3].map(
                  () => html`<div class="skeleton" data-skeleton-row></div>`
                )
              : this.failed && !this.turns.length
                ? html`<p class="notice" role="alert">
                    Updates stopped. Showing the last received turn.
                    <button
                      type="button"
                      class="jump"
                      @click=${() => void this.load()}
                    >
                      Retry
                    </button>
                  </p>`
                : !this.turns.length
                  ? html`<p class="notice">
                      ${this.ended ? 'This session has no recorded turns.' : 'This session has no recorded turns yet.'}
                    </p>`
                  : html`${this.turns.every((t) => !t.answer && !this.recordings.get(t.id)?.replies.size) ? html`<p class="missing">No reply text is available for these turns.</p>` : nothing}
                      <ol>
                        ${repeat(
                          this.turns,
                          (turn) => turn.id,
                          (turn) => this.renderTurn(turn)
                        )}
                      </ol>
                      ${
                        this.nextAfter
                          ? html`<button
                              type="button"
                              class="later"
                              data-testid="later-turns"
                              ?disabled=${this.loadingLater}
                              @click=${() => void this.later()}
                            >
                              Later turns
                            </button>`
                          : nothing
                      }`
          }
        </div>
        ${
          !this.follow.following
            ? html`<button
                type="button"
                class="jump"
                data-testid="jump-latest"
                @click=${() => this.jumpToLatest()}
              >
                ${jumpToLatestLabel(this.unread, 'turn')}
              </button>`
            : nothing
        }
      </div>
      <span class="sr" role="status" aria-live="polite"
        >${this.announcement}</span
      >`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-live-transcript': SessionLiveTranscript;
  }
}
