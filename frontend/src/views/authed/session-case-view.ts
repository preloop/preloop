/**
 * Case · Session, the new console's single session page.
 *
 * One Lit case with three mode adapters: Live (the conversation, with
 * Requests as a finer granularity, and the composer docked under it),
 * Replay (recorded events only, never a model call) and Optimize. The
 * reader underneath is the existing observer in single-session mode: it
 * reads the authorized detail and a bounded turn window, never the list.
 *
 * A hosted flow thread (`thread-<conversation>`) opens here too, in Live:
 * the same bounded transcript read from the conversation, the composer
 * sending through the conversation's owner admission and request id, and
 * no takeover. Replay and Optimize need a recorded runtime session, so an
 * unbound thread offers Live only.
 *
 * "In this case" holds Asked by, Rules evaluated, Result, Cost and Record
 * from one scoped read, beside the case's links.
 *
 * The same page opens as an independent window (`?window=1`): the shell
 * drops its bars and this case draws a compact header. Every copy of one
 * session keeps its own follow position, draft, unread count and mode, and
 * rereads turns and controller from the server on a hint from another copy.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import { onLiveReturn } from '../../utils/live-return';
import '../../components/work-case';
import '../../components/preloop-session-observer';
import type { EarlyDetail } from '../../components/preloop-session-observer';
import '../../components/talk-composer';
import '../../components/session-live-transcript';
import type { SessionLiveTranscript } from '../../components/session-live-transcript';
import type { PreloopAgentActivity } from '../../components/preloop-agent-panel';
import { ConversationRoom } from '../../controllers/conversation-room';
import {
  CaseOptimization,
  caseOptimizationStyles,
} from '../../components/session-case-optimization';
import '../../components/session-case-blocks';
import './worker-results-view';
import '../../components/session-subagents';
import { costText } from '../../components/session-case-blocks';
import {
  confirmEndSession,
  pauseAgent,
  confirmStopRunner,
} from '../../components/session-end';
import { showToast } from '../../components/confirm-dialog';
import '../../components/session-new-dialog';
import type { CaseLink } from '../../work-case-api';
import type { ChipTone, CaseTab } from '../../components/work-case';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../console-session';
import {
  beginSessionCase,
  readSessionCase,
  resolveSession,
  SessionReadError,
  type SessionCase,
  type SessionRow,
} from '../../session-reader-api';
import {
  conversationCanSend,
  conversationLabel,
  conversationPlaceholder,
  conversationRequest,
  type FlowConversation,
} from '../../utils/flow-conversations';
import {
  getAccountAgent,
  getAccountRuntimeSessionDetail,
  getFeatures,
} from '../../api';
import { hasPermission } from '../../permissions';
import { Router } from '../../router';
import type { ManagedAgentSummary } from '../../types';
import {
  legacySessionReader,
  replaceRoute,
} from '../../utils/runtime-session-route';
import {
  openSessionWindow,
  parseSessionCaseQuery,
  SESSION_NARROW_QUERY,
  sessionCaseHref,
  sessionEntryMode,
  sessionCopyLink,
  SessionSync,
  type SessionCaseQuery,
  type SessionHint,
  type SessionMode,
} from '../../utils/session-window';
import { serverTranscriptionAllowed } from '../../utils/speech-capture';
import { sessionLabels } from '../../utils/session-labels';
import { sessionDocumentTitle, sessionTitle } from '../../utils/session-title';
import { pageTitle } from '../../utils/page-title';
import { formatRelativeTime } from '../../utils/date';
import { duration } from '../../components/session-table';
import { offlineReasonText } from '../../utils/talk-control';
import { stateLabels } from './session-criteria';

/** Shown under the composer before the first local send and after release. */
export const TAKEOVER_NOTICE = 'Sending takes control until you release it.';
export const NO_ACCESS = 'This session is unavailable to you.';
/**
 * The shared access request only takes the person's own refused approval
 * case, so a refused session read cannot open it. Give truthful guidance
 * that is the same for a hidden and a missing session.
 */
const SESSIONS_LINK = { href: '/console/sessions', label: 'Go to Sessions' };
export const NO_ACCESS_HELP =
  'To see it, ask an admin of this account for access to sessions.';
/** The header rereads its values this long after a turn changed, and no */
export const FACTS_SETTLE_MS = 500;
/** more often than this while turns keep coming. */
export const FACTS_REREAD_MS = 10_000;
export const UPDATES_STOPPED =
  'Updates stopped. Showing the last received turn.';

type Composer = HTMLElement & {
  release(): Promise<boolean>;
  checkDelivery(): Promise<void>;
  forgetClaim(): void;
  interrupt(): Promise<boolean>;
  focusInput(): void;
  lastControlError: string | null;
};

type Observer = HTMLElement & {
  toggleReplayPlayback(): boolean;
  readonly box: HTMLElement | null;
};

/**
 * Live, Replay, Optimize, in that order; Optimize only when enabled. A hosted
 * thread without a recorded runtime session has Live only.
 */
export function sessionTabs(optimize: boolean, hosted = false): CaseTab[] {
  const tabs: CaseTab[] = [{ id: 'live', label: 'Live' }];
  if (hosted) return tabs;
  tabs.push({ id: 'replay', label: 'Replay' });
  if (optimize) tabs.push({ id: 'optimize', label: 'Optimize' });
  return tabs;
}

/** A runtime binding does not transfer conversation ownership. */
export function isHostedThread(row: SessionRow | null): boolean {
  return !!row?.conversation_id;
}

/** Read-only reason for a hosted thread, or '' when this person may send. */
export function hostedReadOnlyReason(
  row: SessionRow,
  permissions: string[] | null,
  thread: FlowConversation | null
): string {
  if (!hasPermission(permissions, 'execute_flows'))
    return 'You can read this conversation. Sending needs permission to run flows. Ask an administrator for access.';
  if (!row.control.owner)
    return 'Only the person who started this conversation can send in it. Start your own conversation from the flow.';
  if (
    row.state === 'ended' ||
    thread?.state === 'ended' ||
    thread?.state === 'failed'
  )
    return 'This conversation has ended. Start a new conversation from the flow.';
  if (!thread)
    return 'Checking the conversation. Reload if it does not connect.';
  if (thread.turns >= thread.max_turns)
    return 'This conversation reached its turn limit. Start a new one from the flow.';
  if (!thread.can_write)
    return 'Only the person who started this conversation can send in it. Start your own conversation from the flow.';
  return '';
}

/** Hosted facts: state, remaining turns and the idle deadline. */
export function hostedFacts(
  row: SessionRow,
  thread: FlowConversation | null
): string[] {
  const facts: string[] = [];
  if (thread) facts.push(conversationLabel(thread));
  if (thread) facts.push(thread.turns + ' of ' + thread.max_turns + ' turns');
  else if (row.control.remaining_turns !== null)
    facts.push(row.control.remaining_turns + ' turns left');
  return facts;
}

/** A light read of a thread's state: the header without its messages. */
export function readThreadState(
  conversationId: string
): Promise<FlowConversation> {
  return conversationRequest<FlowConversation>(
    'flow-conversations/' +
      encodeURIComponent(conversationId) +
      '?after_turn=2147483647'
  );
}

const STATE_TONE: Record<SessionRow['state'], ChipTone> = {
  live: 'ok',
  idle: '',
  ended: '',
};

/** Who holds the session, as the header says it. */
export function controllerLabel(row: SessionRow): string {
  switch (row.control.controller) {
    case 'you':
      return 'You have control';
    case 'other':
      return 'Another person has control';
    case 'local':
      return 'Local session';
    default:
      return '';
  }
}

/**
 * Why Live has no Send, or '' when this person may send. Read-only Live has
 * no primary and says why next to where the composer would be.
 */
export function readOnlyReason(
  row: SessionRow,
  permissions: string[] | null,
  agent: ManagedAgentSummary | null
): string {
  if (!hasPermission(permissions, 'control_managed_agent'))
    return 'You can read this session. Sending needs permission to control this agent. Ask an administrator for access.';
  if (!row.agent_id || !row.runtime_session_id)
    return 'No managed agent runs this session. Start a session on a managed agent to send prompts.';
  if (row.state === 'ended')
    return 'This session has ended. Start a new session to continue.';
  if (row.control.controller === 'other')
    return 'Another person has control of this session. Ask them to release it.';
  if (row.control.delivery === 'blocked') {
    const reason = row.control.blocked_reason;
    if (reason === 'sidecar_update_required')
      return 'Update the agent control plugin and reconnect the agent to send prompts.';
    if (reason === 'permission')
      return 'Ask an administrator for permission to control this agent.';
    if (reason === 'subagent')
      return 'This is a worker session. Send a prompt in the parent session.';
    if (reason === 'pane_closed' || reason === 'herdr_unavailable')
      return 'The terminal pane closed. Open a new session to continue.';
    if (
      reason === 'ownership' ||
      reason === 'session_owner_unknown' ||
      reason === 'session_directory_unknown'
    )
      return 'Control of this session could not be verified. Resume it locally in its original directory, then retry.';
    if (reason === 'unreachable' || reason === 'session_unavailable')
      return 'The agent cannot reach this session. Resume it locally, then retry.';
    const code = row.control.offline_reason;
    const why = offlineReasonText(code);
    if (code === 'not_installed')
      return (
        (why ?? '') + ' Install the plugin on this agent to send from here.'
      );
    if (code === 'agent_inactive')
      return (why ?? '') + ' Reactivate the agent to send messages.';
    return why
      ? 'Sending is unavailable. ' + why + ' Reconnect the agent and retry.'
      : 'Sending is unavailable because the control channel could not be verified. Reconnect the agent and retry.';
  }
  if (!agent) return 'Checking whether this agent can receive a prompt.';
  return '';
}

export { duration as caseDuration };

/**
 * The header facts, most useful first. Missing values are named; an unknown
 * controller is left out, since no one can hold such a session.
 */
export function sessionFacts(
  row: SessionRow,
  cost?: SessionCase['cost'] | null
): string[] {
  const facts: string[] = [];
  const labels = sessionLabels(row);
  if (labels) facts.push(labels);
  if (row.agent_name) facts.push(row.agent_name);
  facts.push(row.model || 'Model not reported');
  facts.push('Started ' + formatRelativeTime(row.started_at));
  facts.push(duration(row.duration_seconds));
  facts.push(
    row.turn_count === 1 ? '1 turn' : row.turn_count.toLocaleString() + ' turns'
  );
  // The summary can be cached or come from a server without a cost decision.
  if (cost?.visible === true && row.cost_withheld === false) {
    if (!cost.metered) facts.push('Cost not metered');
    else if (cost.currency === 'MIXED') facts.push('Multiple currencies');
    else if (
      !cost.subscription?.request_count &&
      (!cost.currency ||
        cost.unpriced_requests == null ||
        (cost.estimated_cost == null && cost.unpriced_requests > 0))
    )
      facts.push('Price unknown');
    else if (
      cost.estimated_cost == null &&
      !cost.subscription?.request_count &&
      cost.failed_requests !== cost.requests
    )
      facts.push('No cost recorded');
    else facts.push(costText(cost).split(' · ')[0]);
  } else if (!cost && row.cost_withheld === false && row.request_count === 0)
    facts.push('Cost not metered');
  const controller = controllerLabel(row);
  if (controller) facts.push(controller);
  return facts;
}

export function sessionLinks(row: SessionRow): CaseLink[] {
  const links: CaseLink[] = [];
  if (row.parent)
    links.push({
      kind: 'session',
      id: row.parent.id,
      label: 'Subagent of ' + row.parent.title,
      href: sessionCaseHref(row.parent.id, { mode: 'live' }),
    });
  if (row.agent_id)
    links.push({
      kind: 'agent',
      id: row.agent_id,
      label: row.agent_name || 'Agent',
      href: '/console/agents/' + encodeURIComponent(row.agent_id),
    });
  if (row.flow_id)
    links.push({
      kind: 'flow',
      id: row.flow_id,
      label: 'Flow',
      href: '/console/flows/' + encodeURIComponent(row.flow_id),
    });
  if (row.execution_id)
    links.push({
      kind: 'run',
      id: row.execution_id,
      label: 'Run',
      href: '/console/runs/' + encodeURIComponent(row.execution_id),
    });
  if (row.runtime_session_id)
    links.push({
      kind: 'session',
      id: row.runtime_session_id,
      label: 'Worker results',
      href:
        '/console/sessions/worker-results?parent=' +
        encodeURIComponent(row.runtime_session_id),
    });
  return links;
}

/** With the new console off, a hosted thread keeps today's Talk reader. */
export function hostedTalkPath(id: string, search: string): string | null {
  const thread = /^thread-([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})$/i.exec(
    id
  );
  if (!thread) return null;
  const params = new URLSearchParams(search);
  const keep = new URLSearchParams();
  for (const key of ['window', 'turn', 'source'])
    if (params.get(key)) keep.set(key, params.get(key)!);
  return (
    '/console/flow-conversations/' +
    thread[1] +
    '/talk' +
    (keep.size ? '?' + keep : '')
  );
}

@customElement('session-case-view')
export class SessionCaseView extends LitElement {
  @state() private sessionId = '';
  @state() private query: SessionCaseQuery = parseSessionCaseQuery('');
  private defaultMode = true;
  /** The worker a supervision alert or an Inbox row points at. */
  @state() private spawnId: string | null = null;
  @state() private row: SessionRow | null = null;
  @state() private loading = true;
  @state() private error = '';
  @state() private noAccess = false;
  @state() private agent: ManagedAgentSummary | null = null;
  @state() private optimize = false;
  @state() private agentEnabled = false;
  private readonly analysis = new CaseOptimization(this, (id) =>
    this.inspectTurn(id)
  );
  private inspecting = false;
  private originalTurn: string | null = null;

  protected updated(): void {
    const id = this.row?.runtime_session_id;
    if (this.hideCost) {
      // A reconnect pauses an outstanding job until both reads settle.
      if (
        (this.freshCase && this.freshSummary) ||
        this.caseFailed ||
        this.error
      )
        this.analysis.reset();
      else this.analysis.sync(id ?? '', false);
      return;
    }
    this.analysis.sync(
      id ?? '',
      Boolean(id && this.optimize && this.query.mode === 'optimize')
    );
  }

  private inspectTurn(id: string): void {
    this.originalTurn = this.query.turn;
    this.inspecting = true;
    this.setTurn(id);
    this.selectMode('live');
    void this.updateComplete.then(() =>
      this.shadowRoot?.querySelector<HTMLElement>('.return-analysis')?.focus()
    );
  }

  private setTurn(id: string | null): void {
    this.query = { ...this.query, turn: id };
    const url = new URL(location.href);
    if (id) url.searchParams.set('turn', id);
    else url.searchParams.delete('turn');
    history.replaceState(history.state, '', url);
  }

  @state() private playing = false;
  /** False once the replay said it holds nothing to play. */
  @state() private replayable = true;
  /** This window claimed control by sending; cleared on release. */
  @state() private claimed = false;
  @state() private sentHere = false;
  @state() private releasing = false;
  @state() private controlError = '';
  @state() private narrow = false;
  @state() private ready = false;
  @state() private caseData: SessionCase | null = null;
  @state() private caseFailed = false;
  /** The hosted thread's state, for its composer and facts. */
  @state() private thread: FlowConversation | null = null;
  @state() private threadError = '';
  @state() private ending = false;
  private threadRequestId: string | null = null;
  private threadRequestText = '';
  private threadTimer: number | null = null;
  private caseFor = '';
  @state() private freshSummary = false;
  @state() private freshCase = false;
  private caseRevision = 0;
  @state() private readerRefused = false;

  private refuseSpend(): void {
    this.readerRefused = true;
    currentConsoleSession()?.cache.invalidateList('session.analysis');
  }

  private get hideCost(): boolean {
    const session = currentConsoleSession();
    return (
      this.readerRefused ||
      !session?.enabled ||
      !hasPermission(session.permissions, 'view_cost') ||
      !this.freshSummary ||
      !this.freshCase ||
      this.row?.cost_withheld !== false ||
      this.caseData?.cost?.visible !== true ||
      this.caseData.id !== this.row.id
    );
  }

  private get visibleCase(): SessionCase | null {
    if (!this.caseData || !this.hideCost) return this.caseData;
    return {
      ...this.caseData,
      cost: {
        ...this.caseData.cost,
        visible: false,
        estimated_cost: null,
        spend_href: null,
      },
    };
  }
  /** The thread alias of a bound session, so its hints reach this copy. */
  private aliasSync: SessionSync | null = null;
  private forgetScope?: () => void;

  private get composer(): Composer | null {
    return this.renderRoot.querySelector('talk-composer') as Composer | null;
  }

  private get observer(): Observer | null {
    return this.renderRoot.querySelector(
      'preloop-session-observer'
    ) as Observer | null;
  }

  private get reasonEl(): HTMLElement | null {
    return this.renderRoot.querySelector('#read-only-reason');
  }

  private sync: SessionSync | null = null;
  private reads: AbortController | null = null;
  private generation = 0;
  private composeFocused = false;
  /** Constructed for its effect: the conversation ends above the box. */
  private readonly room = new ConversationRoom(this, () => {
    const find = <T extends Element>(selector: string): T | null =>
      this.renderRoot.querySelector<T>(selector);
    const reader = find<HTMLElement>('.reader');
    const conversation =
      find<SessionLiveTranscript>('session-live-transcript') ?? this.observer;
    const dock = find<HTMLElement>('.dock:not([hidden])');
    return reader && conversation && dock
      ? {
          reader,
          conversation,
          dock,
          request: () =>
            find<PreloopAgentActivity>('preloop-agent-activity')?.waiting,
        }
      : null;
  });
  private media?: MediaQueryList;
  private readonly onMedia = (event: { matches: boolean }): void => {
    this.narrow = event.matches;
    this.condensed = event.matches;
  };
  /**
   * A phone gives the conversation the room the header took, from the first
   * paint. The compact header keeps the task and the state, and "Details"
   * opens the rest.
   */
  @state() private condensed = false;
  /** Only Live gives the header's room to the conversation. */
  private get folded(): boolean {
    return this.condensed && this.query.mode === 'live';
  }
  /** Only a text field: a layout shift under a pressed button eats the click. */
  private readonly condenseToWrite = (event: Event): void => {
    if (event.composedPath()[0] instanceof HTMLTextAreaElement) this.condense();
  };
  private readonly condense = (event?: Event): void => {
    // Moving through the subagents is not reading the conversation.
    const list = this.renderRoot.querySelector('session-subagents');
    if (list && event?.composedPath().includes(list)) return;
    if (this.narrow && this.query.mode === 'live') this.condensed = true;
  };

  static styles = [
    unsafeCSS(consoleStyles),
    caseOptimizationStyles,
    css`
      :host {
        display: block;
      }
      .reader {
        position: relative;
        display: flex;
        flex-direction: column;
        gap: 12px;
        min-width: 0;
        /* Lets the page scroll its end clear of an on-screen keyboard. */
        padding-bottom: var(--session-keyboard, 0px);
      }
      .dock {
        position: sticky;
        bottom: var(--session-keyboard, 0px);
        background: var(--console-surface);
        border-top: var(--console-card-border);
        padding-block: 8px;
        z-index: 1;
      }
      @media (max-width: 767px) {
        /* The page's own bottom padding let text show below the box. */
        .dock::after {
          content: '';
          position: absolute;
          top: 100%;
          inset-inline: 0;
          height: var(--sl-spacing-x-large);
          background: var(--console-page-background, var(--sl-color-neutral-0));
        }
        /* The subagents fold away with the header; "Details" brings both back. */
        .reader.condensed session-subagents {
          display: none;
        }
      }
      button.link {
        font: inherit;
        color: var(--sl-color-primary-600);
        background: none;
        border: none;
        cursor: pointer;
        min-height: 32px;
      }
      .notice {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: 6px 0 0;
      }
      .reason {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        padding: 12px 0;
      }
      .reason:focus {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
        justify-content: flex-end;
      }
      .danger-item::part(base) {
        color: var(--sl-color-danger-700);
      }
      .ended-note {
        color: var(--sl-color-neutral-700);
        font-size: var(--console-text-meta);
      }
      .control-error {
        color: var(--sl-color-danger-600);
        font-size: var(--console-text-meta);
      }
      /* A secondary button, like its neighbours, though it stays a link
         so new-tab gestures keep working. */
      a.window-link {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 32px;
        box-sizing: border-box;
        padding: 0 12px;
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-input-border-radius-small);
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        font-size: var(--sl-button-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        text-decoration: none;
      }
      a.window-link:hover {
        border-color: var(--sl-color-primary-300);
        color: var(--sl-color-primary-700);
      }
      a.window-link:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .actions sl-button {
          --sl-input-height-small: 44px;
        }
        a.window-link,
        .actions sl-button::part(base) {
          min-height: 44px;
          align-items: center;
        }
      }
      [hidden] {
        display: none !important;
      }
    `,
  ];

  private readEntry(search: string): void {
    const params = new URLSearchParams(search);
    this.query = parseSessionCaseQuery(search);
    this.spawnId = params.get('spawn_id');
    this.defaultMode =
      !params.has('mode') &&
      !params.has('replay') &&
      !this.query.turn &&
      !this.query.compose &&
      !params.has('artifact') &&
      !params.has('spawn_id');
  }

  onAfterEnter(location: {
    params: { sessionId?: string };
    search?: string;
  }): void {
    const id = String(location.params.sessionId ?? '');
    this.readEntry(location.search ?? window.location.search);
    if (id !== this.sessionId) {
      this.sessionId = id;
      this.reset();
      if (this.ready) void this.start();
    } else if (this.row && this.defaultMode) {
      this.selectMode(sessionEntryMode(this.row));
    }
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.sessionId) {
      const match = /^\/console\/sessions\/([^/?#]+)/.exec(location.pathname);
      if (match) this.sessionId = decodeURIComponent(match[1]!);
      this.readEntry(location.search);
    }
    this.media = matchMedia(SESSION_NARROW_QUERY);
    this.narrow = this.condensed = this.media.matches;
    this.media.addEventListener('change', this.onMedia);
    this.stopReturn = onLiveReturn(() => {
      if (this.row) this.followFacts();
    });
    void consoleSessionReady().then(() => {
      if (!this.isConnected) return;
      this.ready = true;
      void this.start();
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.media?.removeEventListener('change', this.onMedia);
    this.stopReturn?.();
    this.stopReads();
  }

  private reset(): void {
    this.stopReads();
    this.condensed = this.narrow;
    this.row = null;
    this.agent = null;
    this.agentFor = '';
    this.loading = true;
    this.error = '';
    this.noAccess = false;
    this.agentFor = '';
    this.playing = false;
    this.replayable = true;
    this.releasing = false;
    this.claimed = false;
    this.sentHere = false;
    this.controlError = '';
    this.composeFocused = false;
    this.caseData = null;
    this.caseFailed = false;
    this.thread = null;
    this.agentEnabled = false;
    this.threadError = '';
    this.ending = false;
    this.ended = null;
    this.threadRequestId = null;
    this.threadRequestText = '';
  }

  /** One read may still be from before the end. Live after it is a new call. */
  private sawEnd = false;

  private stopReads(): void {
    this.forgetScope?.();
    this.forgetScope = undefined;
    this.analysis.reset();
    this.caseFor = '';
    this.detail = undefined;
    this.freshCase = this.freshSummary = false;
    this.inspecting = false;
    this.generation++;
    this.reads?.abort();
    this.reads = null;
    this.sync?.close();
    this.sync = null;
    this.aliasSync?.close();
    this.aliasSync = null;
    if (this.threadTimer !== null) window.clearTimeout(this.threadTimer);
    this.threadTimer = null;
    if (this.factsTimer !== null) window.clearTimeout(this.factsTimer);
    this.factsTimer = null;
    this.factsReadAt = 0;
  }

  /** Switch off, hosted thread or a real session case. */
  private async start(): Promise<void> {
    if (!this.sessionId) return;
    const session = currentConsoleSession();
    if (!session?.enabled) {
      await replaceRoute(
        hostedTalkPath(this.sessionId, location.search) ??
          legacySessionReader(this.sessionId, location.search, location.hash)
      );
      return;
    }
    const url = new URL(location.href);
    if (url.searchParams.has('q') || url.searchParams.has('searchRef')) {
      url.searchParams.delete('q');
      url.searchParams.delete('searchRef');
      history.replaceState(history.state, '', url);
    }
    this.sync?.close();
    this.forgetScope?.();
    this.forgetScope = session.cache.onDispose(() => {
      this.loseAccess();
      document.title = pageTitle('Console');
    });
    this.sync = new SessionSync(
      session.cache.scope.account,
      this.sessionId,
      (hint) => this.onHint(hint),
      () => {
        this.refresh();
        void this.composer?.checkDelivery();
      }
    );
    const generation = this.generation;
    void getFeatures()
      .then((features) => {
        if (generation !== this.generation) return;
        if (session.cache.disposed) return;
        this.agentEnabled = features.features?.preloop_agent === true;
        this.optimize = features.features?.session_optimization === true;
        if (!this.optimize && this.query.mode === 'optimize')
          this.selectMode('live');
      })
      .catch(() => {
        if (generation === this.generation) {
          this.agentEnabled = false;
          this.optimize = false;
          if (this.query.mode === 'optimize') this.selectMode('live');
        }
      });
    this.load();
  }

  /** Cached summary first, then the server's answer. Never the list. */
  private load(): void {
    const session = currentConsoleSession();
    if (!session || !this.sessionId) return;
    this.readerRefused = false;
    this.freshSummary = this.freshCase = false;
    this.reads?.abort();
    const reads = new AbortController();
    this.reads = reads;
    const generation = this.generation;
    const id = this.sessionId;
    let read;
    try {
      read = session.cache.read<SessionRow>(
        { resource: 'session.summary', filters: { id } },
        (signal) => resolveSession(id, signal),
        reads.signal
      );
    } catch {
      return;
    }
    if (read.hit) this.apply(read.hit.value);
    else {
      // Neither needs the summary, only its address. The summary still
      // decides whether this person sees anything.
      beginSessionCase(session.cache, id, reads.signal);
      this.beginDetail(id);
    }
    read.refresh.then(
      (row) => {
        if (
          generation !== this.generation ||
          reads.signal.aborted ||
          session.cache.disposed
        )
          return;
        this.freshSummary = true;
        if (row.cost_withheld !== false) this.refuseSpend();
        this.apply(row);
      },
      (error: unknown) => {
        if (generation !== this.generation || reads.signal.aborted) return;
        this.loading = false;
        const status =
          error instanceof SessionReadError
            ? error.status
            : (error as { status?: number } | null)?.status;
        if (status === 401 || status === 403 || status === 404)
          this.loseAccess();
        else this.error = UPDATES_STOPPED;
      }
    );
  }

  /** The transcript's own first read, for the reader that mounts next. */
  private detail?: EarlyDetail;
  private beginDetail(id: string): void {
    this.detail = undefined;
    // Live follows turns. Only Replay and Requests open with this read.
    if (!this.defaultMode && this.query.mode === 'live' && !this.query.requests)
      return;
    // A thread alias names a conversation. Only the summary knows its session.
    if (!/^[\da-f]{8}(-[\da-f]{4}){3}-[\da-f]{12}$/i.test(id)) return;
    const read = getAccountRuntimeSessionDetail(id);
    read.catch(() => undefined);
    this.detail = { id: id.toLowerCase(), read };
  }

  private apply(row: SessionRow): void {
    if (this.row?.agent_id !== row.agent_id) {
      this.agentFor = '';
      this.agent = null;
      this.claimed = this.sentHere = false;
    }
    // Decide once on entry. Refreshes, disconnects and explicit handoffs
    // must not move a reader away from the mode they selected.
    if (!this.row && this.defaultMode) this.selectMode(sessionEntryMode(row));
    this.row = row;
    this.loading = false;
    this.error = '';
    if (this.ended && !this.ended.again) {
      // Live again after the end: calls kept coming.
      if (this.sawEnd && row.state !== 'ended')
        this.ended = { ...this.ended, again: true };
      this.sawEnd = true;
      if (this.isConnected && !document.hidden) this.followFacts();
    }
    if (row.control.controller === 'you' || row.control.controller === 'other')
      this.claimed = false;
    document.title = pageTitle(sessionDocumentTitle(row, row.agent_name, ''));
    this.watchAlias(row);
    this.loadCase(row);
    if (isHostedThread(row)) {
      if (!row.runtime_session_id && this.query.mode !== 'live')
        this.selectMode('live');
      void this.loadThread(row);
      void this.focusOnAdmission();
    } else void this.loadAgent(row);
  }

  /**
   * A session bound from a hosted thread also listens on the thread alias,
   * where the agent panel posts its send and release hints.
   */
  private watchAlias(row: SessionRow): void {
    const alias = row.conversation_id ? 'thread-' + row.conversation_id : '';
    const account = currentConsoleSession()?.cache.scope.account ?? '';
    if (!alias || alias === this.sessionId || !account) {
      this.aliasSync?.close();
      this.aliasSync = null;
      return;
    }
    if (this.aliasSync) return;
    this.aliasSync = new SessionSync(
      account,
      alias,
      (hint) => this.onHint(hint),
      () => undefined
    );
  }

  /** The "In this case" blocks: cached first, then the server's answer. */
  private loadCase(row: SessionRow): void {
    const session = currentConsoleSession();
    if (!session || this.caseFor === row.id) return;
    this.caseFor = row.id;
    this.caseFailed = this.freshCase = false;
    const revision = ++this.caseRevision;
    const signal = this.reads?.signal;
    const generation = this.generation;
    const id = this.sessionId;
    let read;
    try {
      read = session.cache.read<SessionCase>(
        { resource: 'session.case', filters: { id } },
        (signal) => readSessionCase(id, signal),
        this.reads?.signal
      );
    } catch {
      return;
    }
    const current = () =>
      generation === this.generation &&
      revision === this.caseRevision &&
      !signal?.aborted &&
      currentConsoleSession()?.cache === session.cache &&
      this.row?.id === row.id;
    this.caseData = read.hit?.value.id === row.id ? read.hit.value : null;
    read.refresh.then(
      (data) => {
        if (!current()) return;
        if (data.id !== row.id) {
          this.caseFailed = true;
          return;
        }
        this.caseData = data;
        this.freshCase = true;
        if (data.cost?.visible !== true) this.refuseSpend();
      },
      () => {
        // Access is decided by the summary read; a failed case read only
        // marks the blocks, so the transcript stays readable.
        if (current()) this.caseFailed = true;
      }
    );
  }

  private retryCase(): void {
    if (!this.row) return;
    currentConsoleSession()?.cache.invalidate('session.case');
    this.caseFor = '';
    this.loadCase(this.row);
  }

  /** Thread state for the composer: polled only while busy and visible. */
  private async loadThread(row: SessionRow): Promise<void> {
    const conversation = row.conversation_id;
    if (!conversation) return;
    const generation = this.generation;
    if (this.threadTimer !== null) window.clearTimeout(this.threadTimer);
    this.threadTimer = null;
    try {
      const thread = await readThreadState(conversation);
      if (generation !== this.generation) return;
      this.thread = thread;
      this.threadError = '';
      if (
        (thread.state === 'starting' || thread.state === 'working') &&
        document.visibilityState === 'visible'
      )
        this.threadTimer = window.setTimeout(() => {
          if (this.row) void this.loadThread(this.row);
        }, 2000);
    } catch (error) {
      if (generation !== this.generation) return;
      const status = (error as { status?: number } | null)?.status;
      if (status === 403 || status === 404) this.loseAccess();
    }
  }

  /** Send to a hosted thread with one request id per message text. */
  private sendToThread = async (
    message: string,
    source?: string
  ): Promise<void> => {
    const row = this.row;
    if (!row?.conversation_id) return;
    if (message !== this.threadRequestText || !this.threadRequestId) {
      this.threadRequestId = crypto.randomUUID();
      this.threadRequestText = message;
    }
    const generation = this.generation;
    const thread = await conversationRequest<FlowConversation>(
      'flow-conversations/' +
        encodeURIComponent(row.conversation_id) +
        '/messages',
      {
        message,
        request_id: this.threadRequestId,
        ...(source === 'voice' ? { input_source: 'voice' } : {}),
      }
    );
    this.threadRequestId = null;
    if (generation !== this.generation) return;
    this.thread = thread;
    this.post('send');
    this.refresh();
    void this.transcript?.delta();
    void this.loadThread(row);
  };

  private async endThread(): Promise<void> {
    const row = this.row;
    if (!row?.conversation_id || this.ending) return;
    if (
      !window.confirm(
        'End this conversation? The agent stops and no more turns can be sent.'
      )
    )
      return;
    this.ending = true;
    this.controlError = '';
    try {
      this.thread = await conversationRequest<FlowConversation>(
        'flow-conversations/' +
          encodeURIComponent(row.conversation_id) +
          '/end',
        {}
      );
      this.post('release');
      this.refresh();
    } catch (error) {
      this.controlError =
        error instanceof Error
          ? error.message
          : 'Could not end the conversation.';
    } finally {
      this.ending = false;
    }
  }

  /** The session whose runner was asked to stop; a second press kills. */
  @state() private stoppingRunner = '';

  /** End and runner stop for a recorded session that is still running. */
  private get endable(): { end: boolean; runner: boolean } {
    const row = this.row;
    if (!row?.runtime_session_id || this.hosted || row.state === 'ended')
      return { end: false, runner: false };
    const permissions = currentConsoleSession()?.permissions ?? null;
    return {
      end: hasPermission(permissions, 'manage_runtime_sessions'),
      runner:
        row.source === 'runner_session' &&
        hasPermission(permissions, 'execute_flows'),
    };
  }

  /**
   * An agent whose own key outlived the session this person ended. The page
   * keeps reading, so Ended does not stay up while its calls arrive.
   */
  @state() private ended: {
    agent: { id: string; name: string; can_pause: boolean };
    /** Calls came after the end, and the session is open again. */
    again: boolean;
  } | null = null;

  private async pauseAfterEnd(): Promise<void> {
    const ended = this.ended;
    if (!ended || this.ending) return;
    const generation = this.generation;
    this.ending = true;
    this.controlError = '';
    try {
      const message = await pauseAgent(ended.agent, 'the session page');
      showToast(message, 'success');
      if (generation !== this.generation) return;
      this.ended = null;
      this.refresh();
    } catch (error) {
      if (generation !== this.generation) return;
      this.controlError =
        error instanceof Error ? error.message : 'Could not pause the agent.';
    } finally {
      this.ending = false;
    }
  }

  private renderEnded(): unknown {
    const ended = this.ended;
    if (!ended) return nothing;
    return html`<span
        class="ended-note"
        role="status"
        data-testid="session-ended-note"
        >${
          ended.again
            ? `${ended.agent.name} called again after you ended this session.`
            : `${ended.agent.name} can still call: its own key keeps working. Watching for new calls.`
        }</span
      >${
        ended.agent.can_pause
          ? html`<sl-button
              size="small"
              data-testid="session-pause-agent"
              ?loading=${this.ending}
              @click=${() => void this.pauseAfterEnd()}
              >Pause agent</sl-button
            >`
          : nothing
      }`;
  }

  private async endSession(action: 'end' | 'runner'): Promise<void> {
    const row = this.row;
    const id = row?.runtime_session_id;
    if (!row || !id || this.ending || !this.endable[action]) return;
    const generation = this.generation;
    const session = { id, title: sessionTitle(row), source: row.source };
    this.ending = true;
    this.controlError = '';
    try {
      const ending =
        action === 'end'
          ? await confirmEndSession(session, 'Ended from the session page')
          : null;
      const done =
        action === 'end'
          ? ending
          : await confirmStopRunner(session, this.stoppingRunner === id);
      if (!done || generation !== this.generation) return;
      if (!ending) {
        this.stoppingRunner = id;
        showToast('The runner was asked to stop this session.', 'success');
      } else {
        this.claimed = this.sentHere = false;
        const agent = ending.done === 'ended' ? ending.agent : null;
        this.sawEnd = false;
        this.ended = agent && { agent, again: false };
        showToast(ending.message, agent ? 'warning' : 'success');
      }
      this.post('release');
      this.refresh();
    } catch (error) {
      if (generation !== this.generation) return;
      this.controlError =
        error instanceof Error ? error.message : 'Could not end the session.';
    } finally {
      this.ending = false;
    }
  }

  private get transcript(): (HTMLElement & { delta(): Promise<void> }) | null {
    return this.renderRoot.querySelector('session-live-transcript') as
      (HTMLElement & { delta(): Promise<void> }) | null;
  }

  @state() private agentFailed = false;
  private agentFor = '';

  private async loadAgent(row: SessionRow): Promise<void> {
    const permissions = currentConsoleSession()?.permissions ?? null;
    if (!row.agent_id || !hasPermission(permissions, 'control_managed_agent')) {
      this.agentFor = '';
      this.agent = null;
      void this.focusOnAdmission();
      return;
    }
    if (this.agentFor === row.agent_id) {
      if (this.agent) void this.focusOnAdmission();
      return;
    }
    this.agent = null;
    this.agentFailed = false;
    this.agentFor = row.agent_id;
    const generation = this.generation;
    try {
      const { agent } = await getAccountAgent(row.agent_id, {
        include: [],
        lightweight: true,
      });
      if (generation !== this.generation || this.agentFor !== row.agent_id)
        return;
      if (agent.id !== row.agent_id || this.row?.agent_id !== agent.id) {
        this.agentFor = '';
        this.agentFailed = true;
        return;
      }
      this.agent = agent;
    } catch {
      if (generation !== this.generation || this.agentFor !== row.agent_id)
        return;
      this.agent = null;
      this.agentFor = '';
      this.agentFailed = true;
    }
    void this.focusOnAdmission();
  }

  /** Old Talk links focus the composer once admitted, or the reason. */
  private async focusOnAdmission(): Promise<void> {
    if (!this.query.compose || this.composeFocused || !this.row) return;
    if (this.query.mode !== 'live') return;
    const generation = this.generation;
    this.composeFocused = true;
    await this.updateComplete;
    if (generation !== this.generation || !this.isConnected) return;
    if (this.composer && !this.reason) this.composer.focusInput();
    else this.reasonEl?.focus();
    const url = new URL(location.href);
    url.searchParams.delete('compose');
    history.replaceState(history.state, '', url);
  }

  /** On lost access clear the title, the draft and the evidence here. */
  private loseAccess(): void {
    this.stopReads();
    this.row = null;
    this.agent = null;
    this.caseData = null;
    this.thread = null;
    this.agentEnabled = false;
    this.noAccess = true;
    this.loading = false;
    document.title = pageTitle(NO_ACCESS);
  }

  private refresh(): void {
    if (this.noAccess || !this.sessionId) return;
    currentConsoleSession()?.cache.invalidate('session.summary');
    currentConsoleSession()?.cache.invalidate('session.case');
    this.caseFor = '';
    this.load();
  }

  private factsTimer: number | null = null;
  private factsReadAt = 0;
  private stopReturn?: () => void;

  /** Turns changed: the header and "In this case" follow, at most so often. */
  private followFacts = (): void => {
    if (this.factsTimer !== null) return;
    const wait = Math.max(
      FACTS_SETTLE_MS,
      this.factsReadAt + FACTS_REREAD_MS - Date.now()
    );
    this.factsTimer = window.setTimeout(() => void this.rereadFacts(), wait);
  };

  /** Replace the shown values in place; a failed read keeps them. */
  private async rereadFacts(): Promise<void> {
    const reads = this.reads;
    const id = this.sessionId;
    const generation = this.generation;
    const revision = this.caseRevision;
    const current = () =>
      generation === this.generation && reads === this.reads && !this.noAccess;
    this.factsReadAt = Date.now();
    const [summary, facts] = await Promise.allSettled([
      resolveSession(id, reads?.signal),
      readSessionCase(id, reads?.signal),
    ]);
    if (generation !== this.generation) return;
    this.factsTimer = null;
    if (!current()) return;
    if (this.ended && !this.ended.again && !document.hidden) this.followFacts();
    if (summary.status === 'rejected') {
      const { status } = (summary.reason ?? {}) as { status?: number };
      if (status === 401 || status === 403 || status === 404) this.loseAccess();
      return;
    }
    const row = summary.value;
    if (row.cost_withheld !== false) this.refuseSpend();
    this.freshSummary = true;
    if (
      facts.status === 'fulfilled' &&
      facts.value.id === row.id &&
      revision === this.caseRevision
    ) {
      this.caseData = facts.value;
      this.freshCase = true;
      this.caseFailed = false;
      if (facts.value.cost?.visible !== true) this.refuseSpend();
    }
    this.apply(row);
  }

  private onHint(hint: SessionHint): void {
    if (hint.kind === 'release') {
      this.claimed = this.sentHere = false;
      this.composer?.forgetClaim();
    }
    if (hint.kind === 'access') {
      this.refresh();
      return;
    }
    // Another copy sent or released: reread turns and controller. Scroll,
    // draft and follow position stay where this window left them.
    this.refresh();
  }

  private post(kind: SessionHint['kind']): void {
    const revision =
      (this.row?.control.version ?? '') + ':' + Date.now().toString(36);
    this.sync?.post(kind, revision);
  }

  private onControlChanged = (event: Event): void => {
    const kind = (event as CustomEvent<{ kind: SessionHint['kind'] }>).detail
      .kind;
    if (kind === 'release') this.claimed = this.sentHere = false;
    if (kind === 'claim') this.claimed = true;
    if (kind === 'send') this.sentHere = true;
    this.refresh();
    this.post(kind);
  };

  private async release(): Promise<void> {
    const composer = this.composer;
    if (!composer || this.releasing) return;
    this.releasing = true;
    this.controlError = '';
    const generation = this.generation;
    const ok = await composer.release();
    if (generation !== this.generation) return;
    this.releasing = false;
    if (this.composer !== composer) return;
    // The talk-control-changed event already refreshed and broadcast.
    if (!ok)
      this.controlError =
        composer.lastControlError || 'Release failed. Try again.';
  }

  private async stop(): Promise<void> {
    const composer = this.composer;
    if (!composer) return;
    this.controlError = '';
    const generation = this.generation;
    const ok = await composer.interrupt();
    if (generation !== this.generation || this.composer !== composer) return;
    if (!ok)
      this.controlError =
        composer.lastControlError || 'Stop failed. Try again.';
  }

  private selectMode(mode: SessionMode, requests = false): void {
    if (mode === this.query.mode && requests === this.query.requests) return;
    if (this.inspecting && mode === 'optimize') {
      this.setTurn(this.originalTurn);
      this.inspecting = false;
    }
    this.query = { ...this.query, mode, requests };
    const url = new URL(location.href);
    url.searchParams.set('mode', mode);
    if (requests) url.searchParams.set('replay', 'timeline');
    else url.searchParams.delete('replay');
    history.replaceState(history.state, '', url);
    if (mode !== 'replay') {
      this.playing = false;
      this.replayable = true;
    }
  }

  private copyLink(): void {
    if (!this.row) return;
    void navigator.clipboard?.writeText(
      sessionCopyLink(this.sessionId, this.query.mode, this.query.turn)
    );
  }

  private get hosted(): boolean {
    return isHostedThread(this.row);
  }

  private get reason(): string {
    if (!this.row) return '';
    if (this.hosted)
      return hostedReadOnlyReason(
        this.row,
        currentConsoleSession()?.permissions ?? null,
        this.thread
      );
    if (this.agentFailed && this.row.control.delivery !== 'blocked')
      return 'Could not load the managed agent. Reload this page to retry.';
    return readOnlyReason(
      this.row,
      currentConsoleSession()?.permissions ?? null,
      this.agent
    );
  }

  /** Header-only Release for the holder, in every mode. */
  private get holder(): boolean {
    // Hosted threads have no takeover, so no Release.
    if (!this.row || this.hosted || !this.agent || this.reason) return false;
    // A claim that succeeded before a failed send still shows Release.
    return this.row.control.can_release || this.claimed;
  }

  private renderActions(): unknown {
    const row = this.row;
    const account = currentConsoleSession()?.cache.scope.account ?? '';
    const turnRunning = ['working', 'waiting_for_approval'].includes(
      row?.control.turn_state ?? ''
    );
    const writable = !!row && !this.reason;
    const endable = this.endable;
    return html`<div class="actions" slot="actions">
      ${
        writable && turnRunning && this.query.mode === 'live'
          ? html`<sl-button
              size="small"
              data-testid="case-stop"
              @click=${() => void this.stop()}
              >Stop</sl-button
            >`
          : nothing
      }
      ${
        this.holder
          ? html`<sl-button
              size="small"
              data-testid="case-release"
              ?loading=${this.releasing}
              @click=${() => void this.release()}
              >${this.controlError ? 'Retry release' : 'Release'}</sl-button
            >`
          : nothing
      }
      ${this.renderEnded()}
      ${
        this.controlError
          ? html`<span class="control-error" role="alert"
              >${this.controlError}</span
            >`
          : nothing
      }
      ${
        this.query.window
          ? html`<a
              class="window-link"
              data-testid="case-full-console"
              href=${sessionCaseHref(this.sessionId, {
                mode: this.query.mode,
                turn: this.query.turn,
                requests: this.query.requests,
              })}
              target="_blank"
              rel="opener"
              >Open in console</a
            >`
          : !this.narrow
            ? html`<a
                class="window-link"
                data-testid="case-open-window"
                aria-label=${'Open ' + (row ? sessionTitle(row) : 'session') + ' in window'}
                href=${sessionCaseHref(this.sessionId, {
                  mode: this.query.mode,
                  turn: this.query.turn,
                  requests: this.query.requests,
                  popup: true,
                })}
                @click=${(event: MouseEvent) =>
                  openSessionWindow(event, account, this.sessionId, {
                    mode: this.query.mode,
                    turn: this.query.turn,
                    requests: this.query.requests,
                  })}
                ><sl-icon name="window-plus"></sl-icon>Open in window</a
              >`
            : nothing
      }
      <sl-dropdown placement="bottom-end" hoist>
        <sl-button slot="trigger" size="small" caret data-testid="case-more"
          >More</sl-button
        >
        <sl-menu>
          <sl-menu-item data-testid="case-copy" @click=${() => this.copyLink()}
            >Copy link</sl-menu-item
          >
          <sl-menu-item
            data-testid="case-sessions"
            @click=${() => Router.go('/console/sessions')}
            >Sessions</sl-menu-item
          >
          ${
            this.canStartSession
              ? html`<sl-menu-item
                  data-testid="case-new-session"
                  @click=${() => this.newSessionDialog?.show()}
                  >New session</sl-menu-item
                >`
              : nothing
          }
          ${
            this.hosted && row && !this.reason
              ? html`<sl-menu-item
                  data-testid="case-end-conversation"
                  ?disabled=${this.ending}
                  @click=${() => void this.endThread()}
                  >End conversation</sl-menu-item
                >`
              : nothing
          }
          ${
            endable.end || endable.runner
              ? html`<sl-divider></sl-divider>`
              : nothing
          }
          ${
            endable.runner
              ? html`<sl-menu-item
                  class="danger-item"
                  data-testid="case-stop-runner"
                  ?disabled=${this.ending}
                  @click=${() => void this.endSession('runner')}
                  >${
                    this.stoppingRunner === row?.runtime_session_id
                      ? 'Kill runner session'
                      : 'Stop runner session'
                  }</sl-menu-item
                >`
              : nothing
          }
          ${
            endable.end
              ? html`<sl-menu-item
                  class="danger-item"
                  data-testid="case-end-session"
                  ?disabled=${this.ending}
                  @click=${() => void this.endSession('end')}
                  >End session</sl-menu-item
                >`
              : nothing
          }
        </sl-menu>
      </sl-dropdown>
      <!-- The primary action sits last, after the secondary buttons. -->
      ${!this.hideCost && this.optimize && row && this.query.mode === 'optimize' ? this.analysis.primary() : nothing}
      ${
        this.query.mode === 'replay' && this.replayable
          ? html`<sl-button
              variant="primary"
              size="small"
              data-testid="case-play"
              @click=${() => {
                this.playing = this.observer?.toggleReplayPlayback() ?? false;
              }}
              ><sl-icon
                slot="prefix"
                name=${this.playing ? 'pause-fill' : 'play-fill'}
              ></sl-icon
              >${this.playing ? 'Pause' : 'Play'}</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  /** New session needs control of a managed agent; opening writes nothing. */
  private get canStartSession(): boolean {
    return hasPermission(
      currentConsoleSession()?.permissions ?? null,
      'control_managed_agent'
    );
  }

  private get newSessionDialog(): (HTMLElement & { show(): void }) | null {
    return this.renderRoot.querySelector('session-new-dialog') as
      (HTMLElement & { show(): void }) | null;
  }

  private onSessionStarted = (event: Event): void => {
    const id = (event as CustomEvent<{ sessionId: string }>).detail.sessionId;
    Router.go(sessionCaseHref(id, { mode: 'live', popup: this.query.window }));
  };

  private dictateThread = async (): Promise<string | null> => {
    const generation = this.generation;
    const { AgentDictation } = await import('../../components/agent-dictation');
    const dialog =
      this.renderRoot.querySelector<InstanceType<typeof AgentDictation>>(
        'agent-dictation'
      );
    if (!dialog || generation !== this.generation || this.reason) return null;
    const words = await dialog.open();
    return generation === this.generation && !this.reason ? words : null;
  };

  /** Hosted Live: the thread's turns, its composer and the agent's activity. */
  private renderHosted(row: SessionRow): unknown {
    const reason = this.reason;
    const thread = this.thread;
    const session = currentConsoleSession();
    const scope = session?.cache.scope;
    const builtin =
      session?.enabled &&
      this.agentEnabled &&
      thread?.builtin_agent === true &&
      thread.id === row.conversation_id;
    if (builtin) void import('../../components/preloop-agent-panel');
    return html`<session-live-transcript
        @session-cost-withheld=${this.refuseSpend}
        @session-turns-changed=${this.followFacts}
        .hideCost=${this.hideCost}
        .conversationId=${row.conversation_id!}
        .ended=${row.state === 'ended' || thread?.state === 'ended' || thread?.state === 'failed'}
        .turnId=${this.query.turn}
        .agentName=${row.agent_name || thread?.flow_name || 'Agent'}
      ></session-live-transcript>
      ${
        builtin && scope
          ? html`<preloop-agent-activity
                data-testid="hosted-activity"
                conversation-id=${row.conversation_id!}
                account=${scope.account}
                person=${scope.effectivePerson}
                ?can-audit=${hasPermission(session.permissions, 'view_audit_logs')}
              ></preloop-agent-activity>
              ${!reason ? html`<agent-dictation scope=${JSON.stringify([scope, thread.id])} ?serverTranscription=${serverTranscriptionAllowed()}></agent-dictation>` : nothing}`
          : nothing
      }
      ${
        reason
          ? html`<p
              id="read-only-reason"
              class="reason"
              tabindex="-1"
              data-testid="read-only-reason"
            >
              ${reason}
            </p>`
          : html`<div class="dock" data-testid="case-dock">
              <talk-composer
                docked
                .sendMessage=${this.sendToThread}
                .dictate=${builtin ? this.dictateThread : null}
                .transportDisabled=${!!thread && !conversationCanSend(thread)}
                .transportPlaceholder=${thread ? conversationPlaceholder(thread) : ''}
                .transportLabel=${thread?.flow_name || row.agent_name || 'the agent'}
                .transportNotice=${thread && !conversationCanSend(thread) ? conversationPlaceholder(thread) : 'Sends the next turn to this conversation.'}
                .sessionSubject=${sessionTitle(row)}
                sourceContext=${new URLSearchParams(location.search).get('source') || 'session-case'}
              ></talk-composer>
              ${
                this.threadError
                  ? html`<p class="control-error" role="alert">
                      ${this.threadError}
                    </p>`
                  : nothing
              }
            </div>`
      }`;
  }

  /** The sessions this one started, folded above every mode. */
  private renderSubagents(row: SessionRow | null): unknown {
    return row?.runtime_session_id && row.subagents
      ? html`<session-subagents
          data-testid="case-subagents"
          .parentId=${row.runtime_session_id}
          .counts=${row.subagents}
        ></session-subagents>`
      : nothing;
  }

  private renderReader(): unknown {
    const row = this.row;
    const reason = this.reason;
    const live = this.query.mode === 'live';
    if (row && this.hosted && live)
      return html`<div
        class="reader ${this.folded ? 'condensed' : ''}"
        slot="reader"
        @wheel=${this.condense}
        @touchmove=${this.condense}
        @focusin=${this.condenseToWrite}
      >
        ${this.renderSubagents(row)} ${this.renderHosted(row)}
      </div>`;
    const showNotice =
      row?.control.delivery === 'send' &&
      !row.control.herdr &&
      !this.claimed &&
      row?.control.controller !== 'you' &&
      !this.sentHere;
    return html`<div
      class="reader ${this.folded ? 'condensed' : ''}"
      slot="reader"
      @wheel=${this.condense}
      @touchmove=${this.condense}
      @focusin=${this.condenseToWrite}
    >
      ${this.renderSubagents(row)}
      ${
        this.inspecting && live
          ? html`<button
              class="link return-analysis"
              @click=${async () => {
                this.selectMode('optimize');
                await this.updateComplete;
                this.analysis.returnFocus();
              }}
            >
              Return to Optimize
            </button>`
          : nothing
      }
      ${
        row?.runtime_session_id &&
        this.optimize &&
        this.query.mode === 'optimize'
          ? this.hideCost
            ? html`<p class="reason">
                ${this.freshSummary && this.freshCase ? 'You need access to this session and its costs to read analysis.' : 'Analysis needs verified cost access.'}
              </p>`
            : this.analysis.render()
          : nothing
      }
      ${
        row?.runtime_session_id && live && !this.query.requests
          ? html`<session-live-transcript
              @session-cost-withheld=${this.refuseSpend}
              @session-turns-changed=${this.followFacts}
              .hideCost=${this.hideCost}
              .sessionId=${row.runtime_session_id}
              .ended=${row.state === 'ended'}
              .turnId=${this.query.turn}
              .agentName=${row.agent_name ?? ''}
            >
              <button
                slot="tools"
                type="button"
                class="link"
                data-testid="open-requests"
                @click=${() => {
                  this.selectMode('live', true);
                }}
              >
                Requests
              </button>
            </session-live-transcript>`
          : nothing
      }
      ${
        row?.runtime_session_id &&
        (this.query.mode === 'replay' || (live && this.query.requests))
          ? html`<preloop-session-observer
              layout="full"
              hideSidebar
              hideListSearch
              listDetail
              showDetail
              .autoSelect=${false}
              @session-cost-withheld=${this.refuseSpend}
              .hideCost=${this.hideCost}
              .sessions=${[]}
              .earlyDetail=${this.detail}
              .selectedSessionId=${row.runtime_session_id}
              .focusTurnId=${this.query.turn}
              .caseMode=${this.query.mode}
              @case-live=${() => this.selectMode('live')}
              defaultReplayMode="conversation"
              .features=${{
                summaries: true,
                optimization: this.optimize,
                auditLinks: true,
                liveFollow: live && row.state !== 'ended',
                // More has it in every mode, away from the playback bar.
                endSession: false,
                similarSessions: true,
                liveDesktop: true,
              }}
              @replay-available=${(
                event: CustomEvent<{ replayable: boolean }>
              ) => {
                this.replayable = event.detail.replayable;
              }}
              @replay-playback=${(event: CustomEvent<{ playing: boolean }>) => {
                this.playing = event.detail.playing;
              }}
            ></preloop-session-observer>`
          : nothing
      }
      ${
        row && !reason && this.agent
          ? html`<div
              class="dock"
              ?inert=${!live}
              ?hidden=${!live}
              data-testid="case-dock"
            >
              <talk-composer
                docked
                .dockHidden=${!live}
                .agent=${this.agent}
                .herdr=${!!row.control.herdr}
                .sessionMode=${row.control.mode}
                .queuedCount=${row.control.queued_prompts}
                .sessionId=${row.runtime_session_id}
                .sessionSubject=${sessionTitle(row)}
                .sessionEnded=${row.state === 'ended'}
                .sessionIdle=${row.state === 'idle'}
                .turnRunning=${['working', 'waiting_for_approval'].includes(
                  row.control.turn_state ?? ''
                )}
                sourceContext=${new URLSearchParams(location.search).get('source') || 'session-case'}
                @talk-access-lost=${() => {
                  this.post('access');
                  this.loseAccess();
                }}
                @talk-control-changed=${this.onControlChanged}
              ></talk-composer>
              ${
                showNotice
                  ? html`<p class="notice" data-testid="takeover-notice">
                      ${TAKEOVER_NOTICE}
                    </p>`
                  : nothing
              }
            </div>`
          : row && live
            ? html`<p
                id="read-only-reason"
                class="reason"
                tabindex="-1"
                data-testid="read-only-reason"
              >
                ${reason}
              </p>`
            : nothing
      }
    </div>`;
  }

  render(): unknown {
    const row = this.row;
    return html`<work-case
        role=${this.noAccess ? 'alert' : nothing}
        kind="session"
        crumb="Sessions"
        crumbHref="/console/sessions"
        ?compact=${this.query.window}
        ?condensed=${this.folded}
        .condensedFact=${row ? sessionLabels(row) : ''}
        @case-expand=${() => (this.condensed = false)}
        .heading=${row ? sessionTitle(row) : ''}
        .chip=${row ? stateLabels[row.state] : ''}
        .chipTone=${row ? STATE_TONE[row.state] : ''}
        .facts=${
          row
            ? this.hosted
              ? [
                  // The thread's turn budget replaces the turn count, and
                  // there is no controller to name without takeover.
                  ...sessionFacts(row, this.visibleCase?.cost).filter(
                    (fact) =>
                      !/ turns?$/.test(fact) && fact !== controllerLabel(row)
                  ),
                  ...hostedFacts(row, this.thread),
                ]
              : sessionFacts(row, this.visibleCase?.cost)
            : []
        }
        .links=${row ? sessionLinks(row) : []}
        .record=${this.caseData?.record}
        ?recordFailed=${this.caseFailed}
        .tabs=${sessionTabs(this.optimize, this.hosted && !row?.runtime_session_id)}
        .tab=${this.query.mode}
        .loading=${this.loading}
        .error=${this.error}
        .noAccess=${this.noAccess ? NO_ACCESS : ''}
        .noAccessHelp=${NO_ACCESS_HELP}
        .noAccessLink=${SESSIONS_LINK}
        .retry=${() => this.refresh()}
        @case-tab=${(event: CustomEvent<{ tab: SessionMode }>) =>
          this.selectMode(event.detail.tab)}
      >
        ${this.noAccess ? nothing : this.renderActions()}
        ${
          row && this.spawnId && !this.noAccess && !this.query.window
            ? html`<worker-results-view
                slot="reader"
                .sessionId=${this.sessionId}
                .spawnId=${this.spawnId}
              ></worker-results-view>`
            : nothing
        }
        ${this.noAccess ? nothing : this.renderReader()}
        ${
          this.noAccess
            ? nothing
            : html`<session-case-blocks
                slot="case-blocks"
                .data=${this.visibleCase}
                .loading=${this.loading || (!this.caseData && !this.caseFailed)}
                .failed=${this.caseFailed}
                .retry=${() => this.retryCase()}
              ></session-case-blocks>`
        }
      </work-case>
      ${
        this.canStartSession && !this.noAccess
          ? html`<session-new-dialog
              .agentId=${row?.agent_id ?? ''}
              @session-new-closed=${() =>
                this.renderRoot
                  .querySelector<HTMLElement>('[data-testid="case-more"]')
                  ?.focus()}
              @session-started=${this.onSessionStarted}
            ></session-new-dialog>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-case-view': SessionCaseView;
  }
}
