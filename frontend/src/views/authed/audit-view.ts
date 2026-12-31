import {
  memberName,
  chosenUsername,
  oauthCaller,
} from '../../utils/member-name';
import { visibleLine, visibleText } from '../../utils/visible-text';
import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
import { disclose } from '../../console-motion';
import { callLabel } from '../../utils/tool-label';
import { onLiveReturn } from '../../utils/live-return';
import { pinControl } from '../../components/pin-view';
import {
  type ConsoleSession,
  consoleSessionReady,
  consoleSessionResolving,
  currentConsoleSession,
} from '../../console-session';
import {
  applyReviewedUndo,
  VERIFY_LATER,
} from '../../components/agent-receipt';
import { type ExportEvidence } from '../../components/export-evidence';
import '../../components/export-evidence';
import { type ConsoleRow } from '../../components/console-windowed-list';
import {
  RecordList,
  recordRead,
  recordStyles,
  badge,
  kept,
  type Selection,
  type Retention,
  primeRecords,
} from './record-list';
import { foldSignIns } from '../../utils/sign-in-records';
import { relativeTime } from '../../utils/relative-time';
import { consoleHref } from '../../console-route-aliases';
import { Router } from '../../router';
import { openSessionWindow, sessionCaseHref } from '../../utils/session-window';
import { auditActor, validInstant } from '../../utils/audit-link';
import { REST_API_PREFIX } from '../../api-path';
import { fleetFindingTitle } from '../../device-fleet-api';
import { gatewayOutcome, humaniseAction } from '../../utils/outcome-label';
import { OUTCOME_CARDS, TEAM_STEPS } from '../../utils/plan-catalogue';
import { requestOutline } from '../../components/approval-request-content';
import { ConsoleStatus } from '../../controllers/console-status';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  replaceListFilters,
  validFilterDate,
} from '../../utils/list-filter-url';
/**
 * Audit Log View - Unified Timeline
 *
 * Displays a single filterable timeline where tool call attempts are primary rows
 * and related events (rule decisions, approval lifecycle) appear as indented
 * sub-rows, correlated by a shared correlation_id.
 */

import { html, css, unsafeCSS, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  AuthedElement,
  fetchWithAuth,
  hasPermission,
  PermissionError,
} from '../../api';
import {
  canWriteToolRules,
  permissionErrorFromResponse,
} from '../../permissions';
import { formatDurationBetween, parseUTCDate } from '../../utils/date';
import { sqlStatements } from '../../utils/sql-inspection';
import { formatCallDuration } from '../../utils/duration';
import { visibleApprovalArguments } from '../../utils/approval-identity';
import { argumentSummary } from '../../utils/argument-summary';
import { ruleArgumentIssue } from '../../utils/rule-arguments';
import {
  ConnectionState,
  unifiedWebSocketManager,
} from '../../services/unified-websocket-manager';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/tag/tag.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '../../table/table-pagination';
import '../../table/table-state';
import {
  readTablePreferences,
  writeTablePreferences,
} from '../../table/table-preferences';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import '../../components/view-header.ts';
import '../../components/audit-integrity-strip';
import '../../components/permission-denied';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import {
  approvalOutcomeLabel,
  approvedCallLabel,
  approvalStatusLabel,
  approvalStatusVariant,
  localPromptAsker,
  localPromptOutcome,
  type LocalPromptFacts,
} from '../../utils/approvals';

interface AuditEvent extends AuditLog {
  group: string;
  agent?: string;
  actor?: string;
  /** Who owns the agent now, for a call with no person behind it. */
  agent_owner?: string | null;
  decision?: string;
  decider?: string;
  via_agent: boolean;
  conversation_id?: string;
  change_id?: string;
  undo_reason?: string;
  retention: Retention;
  approval?: {
    id: string;
    actor?: string;
    /** Where the request stands now, not when the event was written. */
    status?: string;
    did_not_run?: boolean;
    awaiting_poll?: boolean;
    workflow: string;
    workflow_name?: string | null;
    connection?: string;
    requested_at?: string;
    resolved_at?: string;
    rule?: unknown;
    retention: Retention;
  };
}
function isRequestAction(action: string): boolean {
  return (
    action === 'approval_created' ||
    action === 'permission_check' ||
    action.startsWith('policy_')
  );
}

interface GroupPage {
  items: AuditEvent[];
  nextCursor: string | null;
  focus_at: string;
}

/** Filters only the event list can apply; the grouped read has no such field. */
const EVENTS_ONLY: Record<string, string> = {
  q: 'search',
  agent: 'agent',
  actor: 'actor',
  decider: 'decider',
  decision: 'decision',
  conversation_id: 'conversation',
  via_agent: 'Via Preloop agent',
  order: 'sort order',
  approval_id: 'approval',
  flow_execution_id: 'run',
};

/** What each bounded range leaves out, and the next wider one to offer. */
const WIDER: Record<string, { shown: string; next: string; label: string }> = {
  today: { shown: 'today', next: '24h', label: '24 hours' },
  '24h': { shown: 'the last 24 hours', next: '7d', label: '7 days' },
  night: { shown: 'last night', next: '7d', label: '7 days' },
  '7d': { shown: 'the last 7 days', next: '30d', label: '30 days' },
  '30d': { shown: 'the last 30 days', next: 'all', label: 'any time' },
};

export function auditRange(
  range: string,
  now = new Date()
): { start: string; end: string } {
  const end = new Date(now);
  if (range === 'today') {
    const start = new Date(end);
    start.setHours(0, 0, 0, 0);
    return { start: start.toISOString(), end: end.toISOString() };
  }
  if (range === 'night') {
    const start = new Date(end);
    start.setDate(start.getDate() - 1);
    start.setHours(18, 0, 0, 0);
    end.setHours(6, 0, 0, 0);
    return { start: start.toISOString(), end: end.toISOString() };
  }
  const days = range === '30d' ? 30 : range === '7d' ? 7 : 1;
  return {
    start: new Date(end.getTime() - days * 86400000).toISOString(),
    end: end.toISOString(),
  };
}

// Types
interface AuditLog {
  id: string;
  account_id: string;
  user_id: string | null;
  action: string;
  resource_type: string | null;
  resource_id: string | null;
  status: string;
  ip_address: string | null;
  user_agent: string | null;
  details: Record<string, any> | null;
  amount_summary?: string[];
  timestamp: string;
  /**
   * Present only when the timeline payload already carries a chain position.
   * The grouped timeline response in this tree does not add the field, so the
   * seal mark stays hidden until a serializer includes it.
   */
  chain_seq?: number | null;
}

interface SubEvent {
  id: string;
  action: string;
  status: string;
  details: Record<string, any> | null;
  timestamp: string;
}

interface AuditGroup {
  correlation_id: string | null;
  primary_event: AuditLog;
  sub_events: SubEvent[];
  outcome: string;
}

interface GroupedResponse {
  groups: AuditGroup[];
  total: number;
  skip: number;
  limit: number;
  /** The server stopped counting at `total`; more events match. */
  total_capped?: boolean;
}

interface User {
  id: string;
  username: string;
  full_name: string | null;
}

/**
 * The one filter value that stands for the three approval outcomes.
 *
 * Approvals are a single idea to an operator ("show me the decisions") but
 * three actions in the log, and `sl-option` values cannot carry spaces, so
 * the option is one token here and expanded into three `event_type` params
 * when the timeline is fetched.
 */
const APPROVAL_DECISION_FILTER = 'approval_decision';
const APPROVAL_DECISION_ACTIONS = [
  'approval_approved',
  'approval_denied',
  'approval_expired',
];

// Event type filter options
// Sentence case throughout: one dropdown, one dialect.
const EVENT_TYPE_OPTIONS = [
  { value: 'tool_call', label: 'Tool calls' },
  { value: 'query', label: 'Session searches' },
  { value: 'user.login', label: 'Sign-ins' },
  { value: 'audit_chain_verified', label: 'Integrity verifications' },
  { value: APPROVAL_DECISION_FILTER, label: 'Approval decisions' },
  { value: 'model_gateway_request', label: 'Gateway requests' },
  { value: 'runtime_session_created', label: 'Sessions started' },
  { value: 'runtime_session_updated', label: 'Sessions updated' },
  { value: 'runtime_session_ended', label: 'Sessions ended' },
  { value: 'stopped_key_refused', label: 'Stopped keys still tried' },
  { value: 'pull_request_opened', label: 'Pull requests opened' },
  { value: 'config:tool_configuration', label: 'Tool enabled or disabled' },
  { value: 'config:tool_rule', label: 'Rule changes' },
  { value: 'config:approval_workflow', label: 'Approval route changes' },
  { value: 'config:mcp_server', label: 'MCP server changes' },
  { value: 'config:tracker', label: 'Tracker changes' },
  { value: 'config:flow', label: 'Flow changes' },
];

/**
 * Older cores without the focused-entry endpoint fall back to at most four
 * pages of 200 groups to locate a `?event=` link. Current cores fetch the
 * entry directly, so its age does not limit lookup. Its day then becomes the
 * date filter, keeping the filter bar consistent with the focused event.
 */
// Typing in the tool-name search refetches once the user pauses.
const TOOL_SEARCH_DEBOUNCE_MS = 300;
const DEEP_LINK_PAGE_SIZE = 200;
// Live events are coalesced: a short quiet period gathers a burst, and
// refreshes start at most this often while events keep coming.
const LIVE_REFRESH_DEBOUNCE_MS = 400;
const LIVE_REFRESH_MIN_INTERVAL_MS = 2000;
// A slow timeline is refreshed less often: at least this many times its last
// load time apart, up to LIVE_REFRESH_MAX_INTERVAL_MS (#1592).
const LIVE_REFRESH_LOAD_FACTOR = 4;
const LIVE_REFRESH_MAX_INTERVAL_MS = 30000;
// The total is counted up to this many events; past it the page says
// "10K+ events" and pages with Next, without a last page (#1592).
const AUDIT_COUNT_LIMIT = 10000;
const DEEP_LINK_PAGES = 4;

function shiftUtcDate(date: string, days: number): string {
  const shifted = new Date(date);
  shifted.setUTCDate(shifted.getUTCDate() + days);
  return shifted.toISOString().slice(0, 10);
}
/** The fixed console header, which a scrolled-to row must clear. */
const HEADER_OFFSET_PX = 60;

// Outcome filter options. Approval outcomes use the Approvals page words
// (utils/approvals.ts), so a request reads the same on both pages; a policy
// `deny` is "Blocked by rule" so it never reads as a reviewer's denial.
const OUTCOME_OPTIONS = [
  { value: 'allow', label: 'Allowed' },
  { value: 'deny', label: 'Blocked by rule' },
  { value: 'require_approval', label: 'Approval required' },
  { value: 'approved', label: approvalStatusLabel('approved') },
  { value: 'declined', label: approvalStatusLabel('declined') },
  { value: 'executed', label: 'Executed' },
  { value: 'failed', label: 'Failed' },
  { value: 'upstream_error', label: 'Upstream error' },
  { value: 'budget_denied', label: 'Budget denied' },
  { value: 'model_not_allowed', label: 'Model not allowed' },
  { value: 'expired', label: approvalStatusLabel('expired') },
];

/** The id the shared table preferences store this list's page size under. */
const AUDIT_LIST_ID = 'audit-events';
const AUDIT_PAGE_SIZES = [25, 50, 100];

/** Read the first page of the audit log ahead of a likely visit. */
export async function warmAudit(session: ConsoleSession): Promise<void> {
  if (hasPermission(session.permissions, 'view_audit_logs'))
    await primeRecords(
      session.cache,
      'audit.events',
      '/audit-logs/events',
      auditRange('24h'),
      { start: '24h', end: '' }
    );
}

@customElement('audit-view')
export class AuditView extends AuthedElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  // Timeline data
  @state() private _groups: AuditGroup[] = [];
  @state() private _loading = true;
  /**
   * Set once the first timeline answer is in. The chain status chip mounts
   * only then, so its read never competes with the table (#1693).
   */
  @state() private _chainReady = false;
  @state() private _permissionError: PermissionError | null = null;
  /** Why the timeline could not be loaded; shown instead of the empty state. */
  @state() private _loadError: string | null = null;
  @state() private _total = 0;
  /** More events match than were counted: `_total` is a lower bound. */
  @state() private _totalCapped = false;
  @state() private _page = 0;
  @state() private _pageSize = AUDIT_PAGE_SIZES.includes(
    readTablePreferences(AUDIT_LIST_ID)?.pageSize ?? 0
  )
    ? readTablePreferences(AUDIT_LIST_ID)!.pageSize!
    : 25;

  // Filters
  @state() private _actorId = '';
  @state() private _eventTypeFilters: string[] = [];
  @state() private _outcomeFilters: string[] = [];
  /**
   * Several outcomes match a row that carries any of them, not all of them.
   * Set by a link (`outcome_match=any`), such as the Overview's "Failures and
   * denials" card, and kept until the filters are cleared.
   */
  @state() private _outcomeMatchAny = false;
  @state() private _toolNameFilter = '';
  /**
   * Exact tools (repeatable `tool` in the URL): the Overview's Work link
   * names the work tools, which no one substring matches.
   */
  @state() private _toolFilters: string[] = [];
  /**
   * An exact window (`since` and `until` in the URL, ISO instants), from a
   * link that has to match a count to the instant, such as the Overview's
   * Fleet activity. The day inputs show its UTC days; editing either one
   * drops the exact window for the days.
   */
  @state() private _windowSince = '';
  @state() private _windowUntil = '';
  @state() private _startDate = '';
  @state() private _throughDate = '';
  @state() private _minCost = '';
  @state() private _maxCost = '';

  // Expanded groups (correlation_id or primary event id -> expanded)
  @state() private _expandedGroups = new Set<string>();

  // The event a `?event=` link asked for: expanded, scrolled to and marked
  // once the list it lives in has loaded.
  private _deepLinkEventId: string | null = null;
  private _deepLinkPending = false;
  @state() private _highlightedKey: string | null = null;
  private _highlightTimer: number | null = null;

  // Users for display
  @state() private _users: User[] = [];
  private _userMap = new Map<string, User>();

  // Realtime subscription handle + debounced refresh timer.
  private _unsubscribeRealtime: (() => void) | null = null;
  private _refreshTimer: number | null = null;
  // Live refresh coalescing, see _armLiveRefresh.
  private _liveRefreshInFlight = false;
  private _liveRefreshStale = false;
  private _lastLiveRefreshAt = 0;
  // How long the last timeline answer took, which paces live refreshes.
  private _lastLoadMs = 0;
  // Audit row ids announced while a load was in flight, and whether any
  // event came without one. A trailing refresh is only owed for rows the
  // landed answer does not already show.
  private _pendingLiveIds = new Set<string>();
  private _pendingLiveUnknown = false;
  // Bumped by every foreground load, so older answers are not applied.
  private _timelineGeneration = 0;
  // Debounce for the tool-name search box, so typing filters the list.
  private _toolSearchTimer: number | null = null;
  // Live indicator pulse — flips briefly when a websocket event arrives so
  // the user sees the page is wired to the realtime bus.
  @state() private _livePulse = false;
  private _livePulseTimer: number | null = null;

  // DORA exports (#561). Which one is in flight, so only that button spins.
  @state() private _exporting: 'assets' | 'incidents' | null = null;

  // ── Lifecycle ──────────────────────────────────────────────────────

  @state() private moreFilters = false;
  // Undefined while the shell owns the skeleton or the view is detached.
  // Only a resolved classic session needs the legacy controls.
  @state() private timeline?: RecordList<AuditEvent> | null;
  /** Announced since the list was read. The list never moves by itself. */
  @state() private newEvents = new Set<string>();
  /** Something else arrived whose event is not named. */
  @state() private moreNewEvents = false;
  /** Live updates were away, so events may have been missed. */
  @state() private missedEvents = false;
  @state() private socket = unifiedWebSocketManager.getState();
  @state() private extra: Record<string, string> = {};
  @state() private range = '24h';
  /** One line per call with its events inside (`view=calls`), as in Classic. */
  @state() private byCall = false;
  @state() private selected?: GroupPage;
  @state() private focusError = '';
  @state() private focusBusy = false;
  @state() private undoPending = '';
  private focusRequest?: AbortController;
  private forgetScope?: () => void;
  private activeSelection: Selection = {};

  private readRecordLocation(): void {
    this._readFilterLocation();
    const params = new URLSearchParams(location.search);
    this._deepLinkEventId ||= params.get('entry');
    this.byCall = params.get('view') === 'calls';
    this.extra = Object.fromEntries(
      [
        'q',
        'approval_id',
        'flow_execution_id',
        'agent',
        'actor',
        'decider',
        'decision',
        'conversation_id',
        'via_agent',
        'order',
      ].map((key) => [key, params.get(key) ?? ''])
    );
    this.range =
      params.get('range') ||
      (this._startDate || this._throughDate
        ? 'custom'
        : this.extra.approval_id ||
            this.extra.flow_execution_id ||
            this.extra.conversation_id
          ? 'all'
          : '24h');
    this.focusRequest?.abort();
    this.selected = undefined;
    this.focusError = '';
    this.focusBusy = false;
    if (this._deepLinkEventId) void this.reveal(this._deepLinkEventId);
    else {
      this.readEvents();
      this.timeline?.returnToPosition();
    }
  }

  private readEvents(): void {
    this.newEvents = new Set();
    this.moreNewEvents = this.missedEvents = false;
    const params = this._timelineParams(0, 50);
    const selection: Selection = {};
    for (const key of [
      'user_id',
      'outcome_match',
      'tool_name',
      'min_cost',
      'max_cost',
    ]) {
      if (params.get(key)) selection[key] = params.get(key)!;
    }
    for (const key of ['event_type', 'outcome', 'tool']) {
      if (params.has(key)) selection[key] = params.getAll(key);
    }
    for (const [key, value] of Object.entries(this.extra)) {
      if (value) selection[key] = key === 'via_agent' ? value === '1' : value;
    }
    if (this.range === 'custom' || this.range === 'all') {
      selection.start =
        this._windowSince ||
        (this._startDate
          ? new Date(this._startDate).toISOString()
          : '1970-01-01T00:00:00Z');
      selection.end =
        this._windowUntil ||
        (this._throughDate
          ? new Date(shiftUtcDate(this._throughDate, 1)).toISOString()
          : new Date().toISOString());
    } else Object.assign(selection, auditRange(this.range));
    this.activeSelection = selection;
    // An answer for the view or filters the reader left is not shown.
    this._timelineGeneration++;
    if (this.byCall) {
      this._groups = [];
      if (this.eventsOnly().length) return;
      if (!this._users.length) void this._loadUsers();
      void this._loadTimeline();
      return;
    }
    this.timeline?.load(
      selection,
      this.range === 'custom'
        ? selection
        : { ...selection, start: this.range, end: '' }
    );
  }

  /** The filters in use that would have no effect on the grouped list. */
  private eventsOnly(): string[] {
    return Object.keys(EVENTS_ONLY).filter((key) => this.extra[key]);
  }

  private groupByCall(on: boolean): void {
    this.byCall = on;
    this._applyFilters();
  }

  /** The same filters and the same half-open period as the event list. */
  private callParams(): URLSearchParams {
    const params = this._timelineParams(
      this._page * this._pageSize,
      this._pageSize
    );
    const { start, end } = this.activeSelection;
    params.set('start_date', String(start));
    // This read includes its end.
    params.set('end_date', new Date(Date.parse(String(end)) - 1).toISOString());
    return params;
  }

  private callCount(): unknown {
    if (this.eventsOnly().length || this._loadError) return nothing;
    const total = this._total.toLocaleString();
    return html`<span role="status" class="record-count" data-skeleton-count
        >${
          this._loading
            ? html`<span class="pending-count"></span>`
            : `${total}${this._totalCapped ? '+' : ''} ${this._total === 1 ? 'entry' : 'entries'}`
        }</span
      >
      ${
        this._outcomeFilters.length || this._minCost || this._maxCost
          ? html`<span class="meta" data-call-limit
              >Outcome and cost filters check the newest 5,000 entries.</span
            >`
          : nothing
      }`;
  }

  private renderCalls(empty: unknown): unknown {
    const blocked = this.eventsOnly();
    if (blocked.length)
      return html`<p data-events-only>
        Grouping by call cannot use:
        ${blocked.map((key) => EVENTS_ONLY[key]).join(', ')}.
        <button
          @click=${() => {
            this.extra = {
              ...this.extra,
              ...Object.fromEntries(blocked.map((key) => [key, ''])),
            };
            this._applyFilters();
          }}
        >
          Remove and group
        </button>
        <button @click=${() => this.groupByCall(false)}>Show events</button>
      </p>`;
    if (this._loadError)
      return html`<p role="alert">
        Could not load the calls.
        <button @click=${() => void this._loadTimeline()}>Retry</button>
      </p>`;
    if (this._loading)
      return html`<div
        class="record-table"
        aria-busy="true"
        aria-label="Loading calls"
      >
        ${Array.from({ length: 5 }, () => html`<p data-skeleton-row><span class="pending-count"></span></p>`)}
      </div>`;
    if (!this._groups.length) return empty;
    return html`<section class="record-table">
      <h2>By call</h2>
      <div class="timeline">
        ${this.callGroups().map((group) => this._renderGroup(group))}
      </div>
      ${this._renderPagination()}
    </section>`;
  }

  /** One line per sign-in, like the event list. Its second record is inside. */
  private callGroups(): AuditGroup[] {
    const groups = new Map(this._groups.map((g) => [g.primary_event.id, g]));
    const { rows, second } = foldSignIns(
      this._groups.map((group) => group.primary_event)
    );
    return rows.map((row) => {
      const group = groups.get(row.id)!;
      const other = groups.get(second.get(row.id) ?? '');
      return other
        ? {
            ...group,
            sub_events: [
              ...group.sub_events,
              other.primary_event,
              ...other.sub_events,
            ],
          }
        : group;
    });
  }

  private changeRange(range: string): void {
    this.range = range;
    this._startDate = this._throughDate = '';
    this._dropExactWindow();
    this._applyFilters();
  }

  /** Say what the range leaves out, with one press to widen it. */
  private renderWider(buttonOnly = false): unknown {
    const wider = WIDER[this.range];
    if (!wider || this.selected) return nothing;
    const button = html`<button
      class="link"
      data-wider-range
      @click=${() => this.changeRange(wider.next)}
    >
      Show ${wider.label}
    </button>`;
    return buttonOnly
      ? button
      : html`<span class="meta" data-range-note
          >Only ${wider.shown}. Earlier events are not counted. ${button}</span
        >`;
  }

  private changeRecord(key: string, value: string): void {
    this.extra = { ...this.extra, [key]: value };
    this._applyFilters();
  }

  private saveRecordFilters(): void {
    this.focusRequest?.abort();
    this.selected = undefined;
    this.focusError = '';
    this.focusBusy = false;
    this._deepLinkEventId = null;
    const url = new URL(location.href);
    url.searchParams.delete('event');
    url.searchParams.delete('entry');
    url.searchParams.set('range', this.range);
    if (this.byCall) url.searchParams.set('view', 'calls');
    else url.searchParams.delete('view');
    for (const [key, value] of Object.entries(this.extra)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(history.state, '', url);
    this.readEvents();
  }

  private recordLink(id: string): string {
    const url = new URL(location.href);
    url.searchParams.set('event', id);
    return url.pathname + url.search + url.hash;
  }

  private warmGroup(id: string): void {
    const cache = this.timeline?.session.cache;
    if (!cache || cache.disposed) return;
    const key = { resource: 'audit.group', filters: { id } };
    if (!cache.peek(key))
      void cache
        .read<GroupPage>(key, (signal) =>
          recordRead(
            '/audit-logs/events/group?reference=' + encodeURIComponent(id),
            signal
          )
        )
        .refresh.catch(() => undefined);
  }

  private openGroup(id: string): void {
    this.timeline?.rememberPosition();
    history.pushState(history.state, '', this.recordLink(id));
    this._deepLinkEventId = id;
    void this.reveal(id);
  }

  private async reveal(id: string, cursor?: string): Promise<void> {
    const cache = this.timeline?.session.cache;
    if (!cache || cache.disposed) return;
    this.focusRequest?.abort();
    const request = (this.focusRequest = new AbortController());
    this.focusBusy = true;
    this.focusError = '';
    if (!cursor) this.selected = undefined;
    const params = new URLSearchParams({ reference: id });
    if (cursor) params.set('cursor', cursor);
    const read = cache.read<GroupPage>(
      { resource: 'audit.group', filters: { id }, cursor },
      (signal) => recordRead('/audit-logs/events/group?' + params, signal),
      request.signal
    );
    if (!cursor && read.hit) this.selected = read.hit.value;
    try {
      const data = await read.refresh;
      if (request.signal.aborted) return;
      this.selected = cursor
        ? {
            ...data,
            items: [
              ...(this.selected?.items ?? []),
              ...data.items.filter((row) => row.id !== id),
            ],
          }
        : data;
      if (!cursor) {
        const date = new Date(data.focus_at);
        date.setHours(0, 0, 0, 0);
        const start = date.toISOString();
        date.setDate(date.getDate() + 1);
        this.activeSelection = {
          start,
          end: date.toISOString(),
          group_id: data.items[0].group,
        };
        // Keep the original cursor chain and scroll position behind the detail.
        if (!this.timeline?.pager)
          this.timeline?.load({ start, end: date.toISOString() });
        await this.updateComplete;
        this.renderRoot.querySelector<HTMLElement>('#selected-event')?.focus();
      }
    } catch {
      if (!request.signal.aborted)
        this.focusError = 'Event not in this range. Clear filters.';
    } finally {
      if (!request.signal.aborted) this.focusBusy = false;
    }
  }

  private openEvidence(): void {
    if (
      this._deepLinkEventId &&
      (!this.selected || this.focusBusy || this.focusError)
    )
      return;
    void this.renderRoot
      .querySelector<ExportEvidence>('export-evidence')
      ?.open(this.activeSelection);
  }

  private async undo(row: AuditEvent): Promise<void> {
    if (this.undoPending || row.undo_reason || !row.change_id) return;
    const cache = this.timeline!.session.cache;
    this.undoPending = row.id;
    try {
      const path =
        '/agent/changes/' + encodeURIComponent(row.change_id) + '/undo';
      const preview = await recordRead<{
        description: string;
        revision: string;
      }>(path + '/preview', undefined, {});
      if (cache.disposed || !this.isConnected) return;
      if (!preview.description || !/^[a-f0-9]{64}$/.test(preview.revision))
        throw Error(VERIFY_LATER);
      const ok = await confirmDialog({
        title: 'Undo',
        message: preview.description,
        detail: 'Check the current version, permissions and rules again.',
        confirmLabel: 'Undo',
        variant: 'danger',
      });
      if (!ok || cache.disposed || !this.isConnected) return;
      const auditId = await applyReviewedUndo(
        row.change_id,
        row.id,
        row.conversation_id ?? null,
        preview.revision
      );
      if (cache.disposed) return;
      cache.invalidate(
        'audit.events',
        'audit.events.count',
        'audit.group',
        'home'
      );
      if (this.isConnected) this.openGroup(auditId);
    } catch (e) {
      if (!cache.disposed)
        showToast(
          e instanceof Error ? e.message : 'Could not verify yet. Check again.',
          'danger'
        );
    } finally {
      this.undoPending = '';
    }
  }

  private isNotice(row: AuditEvent): boolean {
    return row.action === 'approval_notification_sent';
  }

  private actorFor(row: AuditEvent): string {
    // Preloop itself tells the reviewers; no person or agent sent this.
    if (!row.actor && this.isNotice(row)) return 'Preloop';
    if (row.actor) return row.actor;
    const key = row.details?.api_key_name;
    if (key) return 'Key ' + key;
    // An agent or a person asked for these, whether or not it was recorded.
    const asked =
      row.user_id ||
      row.approval ||
      /^(tool_call|model_gateway_request|policy_)/.test(row.action);
    return asked ? 'Not recorded' : 'System';
  }

  /** The person and the key behind an agent's own call. */
  private behind(row: AuditEvent): unknown {
    const key = row.details?.api_key_name;
    return html`${row.agent_owner ? html`<div>Agent owner · ${row.agent_owner}</div>` : nothing}
    ${key && row.actor ? html`<div>Key · ${key}</div>` : nothing}`;
  }

  /** On a line of its own: the column is too narrow for one more value. */
  private spent(details: AuditEvent['details']): unknown {
    const tokens = this._getEventTokens(details);
    const cost = this._getEventCost(details);
    if (tokens == null && cost == null) return nothing;
    return html`<div class="spent">
      ${tokens == null ? nothing : `${tokens.toLocaleString()} tok`}
      ${tokens == null || cost == null ? nothing : '·'}
      ${cost == null ? nothing : html`<span title=${formatUsdExact(cost)}>${formatUsd(cost)}</span>`}
    </div>`;
  }

  private titleFor(row: AuditEvent): string {
    if (row.via_agent)
      return (
        (row.actor || 'Person') +
        ', via Preloop agent · ' +
        humaniseAction(row.details?.operation_id || row.action) +
        ' · ' +
        (row.details?.change?.target || row.resource_id || '')
      );
    return [
      // The actor line already names an agent that acted for itself.
      row.agent === row.actor ? null : row.agent,
      this._getPrimaryLabel(row),
      row.resource_type === 'approval' ? row.resource_id : null,
    ]
      .filter(Boolean)
      .join(' · ');
  }
  /** The arguments of a call as its record shows them, on one short line. */
  private argumentLine(row: AuditEvent): unknown {
    const args = row.details?.tool_args ?? row.details?.arguments;
    if (
      !args ||
      typeof args !== 'object' ||
      Array.isArray(args) ||
      '_preloop_reference' in args
    )
      return nothing;
    const { line, hidden } = argumentSummary(visibleApprovalArguments(args));
    return line
      ? html`<div class="meta" data-arguments>
          ${line}${hidden ? ` · ${hidden} more` : ''}
        </div>`
      : nothing;
  }

  /** Who made a call and with which key; for the rest, who decided or acted. */
  private whoFor(row: AuditEvent): string {
    if (row.action !== 'tool_call') {
      if (
        row.actor &&
        (isRequestAction(row.action) || row.actor === row.approval?.actor)
      )
        return this.actorFor(row);
      return (!this.isNotice(row) && row.decider) || this.actorFor(row);
    }
    const key = row.actor && row.details?.api_key_name;
    return this.actorFor(row) + (key ? ` with key ${key}` : '');
  }

  /** Who decided the request behind a call, and how long that took. */
  private decided(row: AuditEvent): unknown {
    const request = row.approval;
    if (
      !request ||
      row.action !== 'tool_call' ||
      !['approved', 'declined'].includes(request.status ?? '')
    )
      return nothing;
    const took = request.resolved_at
      ? formatDurationBetween(request.requested_at, request.resolved_at)
      : '';
    return html`<div data-decided>
      ${approvalStatusLabel(request.status!)}${row.decider ? ` by ${row.decider}` : ''}${took ? ` after ${took}` : ''}
    </div>`;
  }

  /** The decision of a prompt Claude Code also asked in its terminal. */
  private localOutcome(row: AuditEvent): string | null {
    const facts = {
      status: row.decision ?? '',
      rule_context: row.approval?.rule as LocalPromptFacts['rule_context'],
    };
    return localPromptOutcome(facts) ? approvalOutcomeLabel(facts) : null;
  }

  private eventBadge(row: AuditEvent): unknown {
    const recorded = row.details?.outcome ?? row.status;
    // A record written while the call waited says "pending" for ever.
    const outcome =
      ['pending', 'pending_approval'].includes(recorded) &&
      row.approval?.status &&
      row.approval.status !== 'pending'
        ? row.approval.status
        : recorded;
    const state = gatewayOutcome(outcome, row.details);
    const local = state === 'expired' && this.localOutcome(row);
    if (local) return badge(local, 'neutral');
    const notRun =
      row.action === 'tool_call' &&
      approvedCallLabel({ ...row.approval, status: state });
    if (notRun) return badge(notRun, 'warning');
    const label =
      (
        {
          success: row.action === 'tool_call' ? 'Allowed' : 'Completed',
          denied: 'Refused',
          failure: 'Failed',
          allow: 'Allowed',
          require_approval: 'Held',
          deny: 'Blocked',
          budget_denied: 'Budget denied',
          model_not_allowed: 'Model not allowed',
          declined: approvalStatusLabel('declined'),
          expired: approvalStatusLabel('expired'),
        } as Record<string, string>
      )[state] || humaniseAction(state);
    return badge(
      label,
      ['success', 'approved', 'allow', 'executed'].includes(state)
        ? 'success'
        : ['failure', 'error', 'failed', 'declined'].includes(state)
          ? 'danger'
          : ['pending', 'require_approval'].includes(state)
            ? 'warning'
            : 'neutral'
    );
  }
  private agentActions(row: AuditEvent): unknown {
    if (!row.via_agent) return nothing;
    const session = this.timeline!.session;
    const thread =
      row.conversation_id &&
      hasPermission(session.permissions, 'view_runtime_sessions')
        ? 'thread-' + row.conversation_id
        : '';
    // The canonical session alias works before a runtime id exists. Open in
    // window follows the same session without taking control.
    return html`${
      thread
        ? html`<a href=${sessionCaseHref(thread)}>Conversation</a>
            <a
              class="open-window"
              href=${sessionCaseHref(thread, { popup: true })}
              @click=${(event: MouseEvent) => {
                const outcome = openSessionWindow(
                  event,
                  session.cache.scope.account,
                  thread
                );
                if (outcome === 'narrow' || outcome === 'link') {
                  event.preventDefault();
                  Router.go(sessionCaseHref(thread));
                }
              }}
              >Open in window</a
            >`
        : nothing
    }
    ${
      row.undo_reason === 'This change was already undone.'
        ? nothing
        : html`<button
            ?disabled=${!!row.undo_reason || !!this.undoPending}
            @click=${() => this.undo(row)}
          >
            ${this.undoPending === row.id ? 'Checking…' : 'Undo'}
          </button>`
    }
    ${row.undo_reason ? html`<span>${row.undo_reason}</span>` : nothing}`;
  }

  /** The list keeps its identity until the page's rows change. */
  private signIns?: {
    of: readonly AuditEvent[];
    rows: AuditEvent[];
    second: Map<string, string>;
  };

  private withoutTwins(rows: readonly AuditEvent[]): AuditEvent[] {
    if (this.signIns?.of !== rows)
      this.signIns = { of: rows, ...foldSignIns(rows) };
    return this.signIns.rows;
  }

  private eventRow(row: AuditEvent): ConsoleRow {
    const second = this.signIns?.second.get(row.id);
    return {
      id: row.id,
      name: this.titleFor(row) + (second ? ' · 2 records' : ''),
      href: this.recordLink(row.id),
      activate: () => this.openGroup(row.id),
      busy: this.focusBusy && row.id === this._deepLinkEventId,
      warm: () => this.warmGroup(row.id),
      annotation: html`${this.argumentLine(row)}${this.agentActions(row)}`,
      facts: [
        this.eventBadge(row),
        html`${this.whoFor(row)} · ${relativeTime(row.timestamp)}
        ${this.decided(row)}
        ${row.action === 'model_gateway_request' ? this.spent(row.details) : nothing}`,
      ],
      actions: html`<div>Actor · ${this.actorFor(row)}</div>
        ${this.behind(row)}
        <div>
          Decision ·
          ${this.localOutcome(row) || row.decision || 'No decision recorded'}
          ${row.decider || ''}
        </div>
        <div>${kept(row.retention)}</div>
        <button @click=${() => this.openGroup(row.id)}>Show details</button>
        ${second ? html`<button @click=${() => this.openGroup(second)}>Show the second record</button>` : nothing}
        <button @click=${() => this._copyRowLink(row.id)}>Copy link</button>`,
    };
  }

  private ruleSession(event: AuditLog): ConsoleSession | null {
    if (event.action !== 'tool_call' || !event.id) return null;
    const session = currentConsoleSession();
    return session &&
      hasPermission(session.permissions, 'manage_tools') &&
      hasPermission(session.permissions, 'view_audit_logs')
      ? session
      : null;
  }

  /** Keep the call id separate from the event that opened a correlated group. */
  private ruleAction(event: AuditLog): unknown {
    const session = this.ruleSession(event);
    if (!session) return nothing;
    const details = event.details;
    const reason =
      ruleArgumentIssue(details?.tool_args ?? details?.arguments, details) ||
      (!details?.tool_name && !event.resource_id
        ? 'The original tool was not recorded.'
        : null);
    if (reason) return html`<span class="meta">${reason}</span>`;

    // Direct writers need the workflow list. The editor can also open a
    // proposal for policy readers who can see the tool.
    const { permissions } = session;
    if (canWriteToolRules(permissions)) {
      if (!hasPermission(permissions, 'view_approvals'))
        return html`<span class="meta"
          >You need permission to view approvals to create a rule.</span
        >`;
    } else if (
      !hasPermission(permissions, 'view_policies') ||
      !hasPermission(permissions, 'view_tools')
    ) {
      return html`<span class="meta"
        >You need permission to manage rules to create a rule.</span
      >`;
    }

    const params = new URLSearchParams({
      from_activity: event.id,
      back: location.pathname + location.search,
    });
    return html`<a href=${consoleHref('/console/rule-editor?' + params)}
      >Create a rule from this call</a
    >`;
  }

  private matchedRule(rule: unknown): unknown {
    const facts = rule as {
      expression?: unknown;
      rule_name?: unknown;
      explanation?: unknown;
    };
    const reason =
      String(facts.expression ?? facts.rule_name).trim() === 'true'
        ? 'Every call requires approval.'
        : (facts.explanation ?? facts.rule_name);
    return html`${typeof reason === 'string' ? html`<p>${visibleLine(reason)}</p>` : nothing}
      <details>
        <summary>Matched rule</summary>
        ${this._renderJsonDetail('Rule details', rule)}
      </details>`;
  }

  private renderSelected(): unknown {
    if (
      !this._deepLinkEventId ||
      (this.focusBusy && !this.selected && this.timeline?.pager?.ready)
    )
      return nothing;
    return html`<section
      class="record-panel"
      tabindex="-1"
      id="selected-event"
      aria-busy=${this.focusBusy}
    >
      <div class="record-tools">
        <h2>Event details</h2>
        <button
          @click=${() => {
            const url = new URL(location.href);
            url.searchParams.delete('event');
            url.searchParams.delete('entry');
            history.replaceState(history.state, '', url);
            this.readRecordLocation();
          }}
        >
          Return to results
        </button>
      </div>
      ${this.focusError ? html`<p role="alert">${this.focusError} <button @click=${() => this.reveal(this._deepLinkEventId!)}>Retry</button></p>` : nothing}
      ${this.focusBusy && !this.selected ? html`<div role="status" aria-label="Reading events">${Array.from({ length: 5 }, () => html`<p data-skeleton-row><span class="pending-count"></span></p>`)}</div>` : nothing}
      ${this.selected ? html`<div class="meta">Selected day · ${new Date(this.selected.focus_at).toLocaleDateString()} · ${Intl.DateTimeFormat().resolvedOptions().timeZone}</div>` : nothing}
      ${this.selected?.items.map(
        (row) =>
          html`<article>
            <strong>${this.titleFor(row)}</strong> ${this.eventBadge(row)}
            ${this._renderSeal(row)}
            <div>
              Actor · ${this.actorFor(row)} ·
              ${new Date(row.timestamp).toLocaleString()}
            </div>
            ${this.behind(row)}
            <div>
              ${this.localOutcome(row) || (row.decision ? humaniseAction(row.decision) : 'No decision recorded')}
              ${row.decider ? 'by ' + row.decider : ''}
            </div>
            ${
              row.approval
                ? html`<a href=${'/console/approvals/' + row.approval.id}
                      >Open case</a
                    >
                    <div>
                      Connection · ${row.approval.connection || 'Unavailable'} ·
                      Route ·
                      ${row.approval.workflow_name || row.approval.workflow}
                    </div>
                    <div>
                      ${row.approval.resolved_at || 'Pending'} ·
                      ${kept(row.approval.retention)}
                    </div>
                    ${row.approval.rule ? this.matchedRule(row.approval.rule) : nothing}`
                : nothing
            }
            ${row.via_agent && row.details?.change ? this._renderJsonDetail('Changes', row.details.change.changes) : nothing}
            ${this._renderEventCostTokens(row.details)}${this._renderEventDetails(row.details)}
            <div class="meta">
              ${row.resource_id ? row.resource_id + ' · ' : ''}${row.id} ·
              ${kept(row.retention)}
            </div>
            <div class="record-tools">
              <button @click=${() => this._copyRowLink(row.id)}>
                Copy link</button
              >${this.agentActions(row)}<a href="/console/audit/records"
                >Records</a
              >
              ${this.ruleAction(row)}
            </div>
          </article>`
      )}
      ${this.selected?.nextCursor ? html`<button ?disabled=${this.focusBusy} @click=${() => this.reveal(this._deepLinkEventId!, this.selected!.nextCursor!)}>Load more</button>` : nothing}
    </section>`;
  }

  @state() private refused = false;

  private renderRecords(): unknown {
    const list = this.timeline!;
    const event = this.selected?.items[0] ?? list.pager?.rows[0];
    // A linked event opens over the event list.
    const calls = this.byCall && !this._deepLinkEventId;
    const empty =
      (calls
        ? !this._loading && !this._loadError && !this._groups.length
        : list.pager?.ready && !list.pager.rows.length) &&
      !this._hasActiveFilters &&
      !Object.values(this.extra).some(Boolean) &&
      this.range === '24h';
    const none = empty
      ? html`<p>No events in the last 24 hours. ${this.renderWider(true)}</p>
          <p>
            Every governed call and decision will appear here.
            <a href="/console/agents">Connect an agent</a>
          </p>`
      : html`<p>
          No events match.
          <button @click=${this._clearFilters}>Clear filters</button>
        </p>`;
    const bounds = this.activeSelection;
    if (list.session.cache.disposed)
      return html`<permission-denied
        required-permission="view_audit_logs"
      ></permission-denied>`;
    return html`<view-header
        headerText="Audit log"
        description="Trace calls, decisions and changes in this account."
        width="wide"
      >
        <sl-button
          size="small"
          variant="primary"
          slot="main-column"
          ?disabled=${!bounds.start || this.focusBusy || !!this.focusError}
          @click=${this.openEvidence}
          >Export evidence</sl-button
        >
      </view-header>
      <div class="records-page">
        <div
          class="record-grid ${this.moreFilters || this.range === 'custom' ? 'filtering' : ''}"
        >
          <div>
            ${this.renderSelected()}
            ${
              this.extra.approval_id ||
              this.extra.flow_execution_id ||
              this.extra.conversation_id
                ? html`<div class="record-tools">
                    ${this.extra.approval_id ? html`<span>Approval · ${this.extra.approval_id}</span>` : nothing}
                    ${this.extra.conversation_id ? html`<span>Conversation · ${this.extra.conversation_id}</span>` : nothing}
                    ${this.extra.flow_execution_id ? html`<span>Run · ${this.extra.flow_execution_id}</span>` : nothing}
                    <button @click=${this._clearFilters}>Clear filters</button>
                  </div>`
                : nothing
            }
            <div class="record-tools page-bar">
              ${
                calls
                  ? nothing
                  : html`<input
                      type="search"
                      aria-label="Search audit log"
                      placeholder="Search audit log"
                      .value=${this.extra.q ?? ''}
                      @input=${(e: Event) => {
                        this.extra = {
                          ...this.extra,
                          q: (e.target as HTMLInputElement).value,
                        };
                        this._cancelToolSearch();
                        this._toolSearchTimer = window.setTimeout(
                          () => this._applyFilters(),
                          250
                        );
                      }}
                    />`
              }
              <page-filters
                @open-change=${(e: CustomEvent<boolean>) => (this.moreFilters = e.detail)}
              >
                <select
                  aria-label="Outcome"
                  .value=${this._outcomeFilters[0] ?? ''}
                  @change=${(e: Event) => {
                    const v = (e.target as HTMLSelectElement).value;
                    this._outcomeFilters = v ? [v] : [];
                    this._applyFilters();
                  }}
                >
                  <option value="">Any state</option>
                  ${OUTCOME_OPTIONS.map((o) => html`<option value=${o.value}>${o.label}</option>`)}
                </select>
                <select
                  aria-label="Time range"
                  .value=${this.range}
                  @change=${(e: Event) => {
                    this.changeRange((e.target as HTMLSelectElement).value);
                  }}
                >
                  <option value="today">
                    Today (${Intl.DateTimeFormat().resolvedOptions().timeZone})
                  </option>
                  <option value="24h">24 hours</option>
                  <option value="night">Last night</option>
                  <option value="7d">7 days</option>
                  <option value="30d">30 days</option>
                  <option value="custom">Custom</option>
                  <option value="all">Any time</option>
                </select>
                ${
                  calls
                    ? nothing
                    : html`<button
                        aria-pressed=${!!this.extra.via_agent}
                        @click=${() => this.changeRecord('via_agent', this.extra.via_agent ? '' : '1')}
                      >
                        ${this.extra.via_agent ? '✓ ' : ''}Via Preloop agent
                      </button>`
                }
                <button
                  aria-pressed=${this.byCall}
                  @click=${() => this.groupByCall(!this.byCall)}
                >
                  ${this.byCall ? '✓ ' : ''}Group by call
                </button>
                <button
                  class="wide-only"
                  aria-expanded=${this.moreFilters}
                  @click=${() => (this.moreFilters = !this.moreFilters)}
                >
                  Filters
                </button>
                ${pinControl('audit', { ...this.extra, q: undefined, range: this.range, outcome: this._outcomeFilters, outcome_match: this._outcomeMatchAny ? 'any' : '', event_type: this._eventTypeFilters, restricted: !!(this.byCall || this._windowSince || this._actorId || this._toolFilters.length || this._toolNameFilter || this._minCost || this._maxCost) })}
              </page-filters>
              ${empty ? nothing : html`${calls ? this.callCount() : list.count()} ${this.renderWider()}`}
            </div>
            ${disclose(
              this.moreFilters || this.range === 'custom',
              () =>
                html`${
                  calls
                    ? nothing
                    : html`<div class="record-fields">
                        ${['agent', 'actor', 'decider', 'conversation_id'].map((k) => html`<label>${humaniseAction(k)}<input .value=${this.extra[k] ?? ''} @change=${(e: Event) => this.changeRecord(k, (e.target as HTMLInputElement).value)} /></label>`)}
                        <label
                          >Decision<select
                            class="page-select"
                            .value=${this.extra.decision || ''}
                            @change=${(e: Event) => this.changeRecord('decision', (e.target as HTMLSelectElement).value)}
                          >
                            <option value="">Any decision</option>
                            ${['approved', 'declined', 'expired', 'pending'].map((d) => html`<option value=${d}>${approvalStatusLabel(d)}</option>`)}
                          </select></label
                        >
                        <label
                          >Sort by<select
                            class="page-select"
                            .value=${this.extra.order || ''}
                            @change=${(e: Event) => this.changeRecord('order', (e.target as HTMLSelectElement).value)}
                          >
                            <option value="">Newest first</option>
                            <option value="oldest">Oldest first</option>
                          </select></label
                        >
                      </div>`
                }
                ${this._renderFilterBar()}${this._renderLinkedScope()}`
            )}
            ${bounds.start && (this.range === 'night' || this.range === 'custom' || this.selected) ? html`<p class="meta">${new Date(String(bounds.start)).toLocaleString()} – ${new Date(String(bounds.end)).toLocaleString()} · ${Intl.DateTimeFormat().resolvedOptions().timeZone}<br />${bounds.start} – ${bounds.end} · UTC</p>` : nothing}
            ${this.selected || empty ? nothing : this.renderLive()}
            ${
              calls
                ? this.renderCalls(none)
                : list.render(
                    'Events',
                    ['Event', 'Outcome', { label: 'Details', wrap: true }],
                    (row) => this.eventRow(row),
                    none,
                    (rows) => this.withoutTwins(rows)
                  )
            }
          </div>
          <aside>
            <h2>In this account</h2>
            <p>Each event shows who asked, who decided and what ran.</p>
            <div class="meta">
              ${event?.retention ? kept(event.retention) : ' '}
            </div>
            <a href="/console/audit/records">Records</a
            ><button class="link" @click=${this.openEvidence}>
              Export evidence
            </button>
            <details>
              <summary>More</summary>
              <button
                class="link"
                @click=${() => this._downloadExport('assets')}
              >
                Asset register
              </button>
              <button
                class="link"
                @click=${() => this._downloadExport('incidents')}
              >
                Incident candidates
              </button>
              <audit-integrity-strip></audit-integrity-strip>
            </details>
          </aside>
        </div>
      </div>
      <export-evidence></export-evidence>`;
  }

  async connectedCallback(): Promise<void> {
    super.connectedCallback();

    const session = consoleSessionResolving()
      ? await consoleSessionReady()
      : currentConsoleSession();
    if (!this.isConnected) return;
    // A page the person may not read asks for nothing: the refusal would be
    // recorded as theirs.
    this.refused =
      !!session?.enabled &&
      !hasPermission(session.permissions, 'view_audit_logs');
    if (this.refused) return;
    if (session?.enabled) {
      this.timeline = new RecordList(
        this,
        session,
        'audit.events',
        '/audit-logs/events',
        () => {
          // The grouped read has its own loading state.
          if (!this.byCall) this._loading = !this.timeline?.pager?.ready;
          if (!this._loading) this._flushStaleLiveRefresh();
          this.requestUpdate();
        }
      );
      this.forgetScope = session.cache.onDispose(() => {
        this.extra = {};
        this.selected = undefined;
        this.activeSelection = {};
        this.requestUpdate();
      });
      this.readRecordLocation();
      window.addEventListener('popstate', this._onFilterPopState);
      this._connectRealtime();
      return;
    }
    this.timeline = null;
    this._readFilterLocation();
    window.addEventListener('popstate', this._onFilterPopState);
    this._loadUsers();
    this._loadTimeline();
    this._connectRealtime();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.focusRequest?.abort();
    this.forgetScope?.();
    this.timeline?.disconnect();
    this.timeline = undefined;
    this._timelineGeneration++;
    window.removeEventListener('popstate', this._onFilterPopState);
    if (this._unsubscribeRealtime) {
      this._unsubscribeRealtime();
      this._unsubscribeRealtime = null;
    }
    if (this._refreshTimer !== null) {
      window.clearTimeout(this._refreshTimer);
      this._refreshTimer = null;
    }
    this._cancelToolSearch();
    if (this._livePulseTimer !== null) {
      window.clearTimeout(this._livePulseTimer);
      this._livePulseTimer = null;
    }
    if (this._highlightTimer !== null) {
      window.clearTimeout(this._highlightTimer);
      this._highlightTimer = null;
    }
  }

  private _connectRealtime() {
    const onAuditEvent = (message?: unknown) =>
      this._scheduleRealtimeRefresh(message);
    this._unsubscribeRealtime = unifiedWebSocketManager.subscribe(
      'audit',
      onAuditEvent
    );
    const unwatch = unifiedWebSocketManager.onStateChange((state) => {
      this.socket = state;
    });
    const unlisten = onLiveReturn(() => {
      if (this.timeline) this.missedEvents = true;
      else onAuditEvent();
    });
    const unsubscribe = this._unsubscribeRealtime;
    this._unsubscribeRealtime = () => {
      unsubscribe();
      unwatch();
      unlisten();
    };
    void unifiedWebSocketManager.connect();
  }

  private _scheduleRealtimeRefresh(message?: unknown) {
    // Pulse the live indicator immediately so the user sees feedback even
    // before the coalesced refetch actually runs.
    this._livePulse = true;
    if (this._livePulseTimer !== null) {
      window.clearTimeout(this._livePulseTimer);
    }
    this._livePulseTimer = window.setTimeout(() => {
      this._livePulse = false;
      this._livePulseTimer = null;
    }, 1500);
    const id = this._liveEventId(message);
    if (this.timeline) {
      this.noteEvent(id);
      return;
    }
    if (id && this._shownEventIds().has(id)) return;
    if (this._liveRefreshInFlight || this._loading) {
      if (id) this._pendingLiveIds.add(id);
      else this._pendingLiveUnknown = true;
    }
    this._armLiveRefresh();
  }

  /**
   * Count an announced event instead of reading the list again under a
   * reader. One request is announced twice, by the gateway and by the audit
   * writer, so only the writer's row id is counted.
   */
  private noteEvent(id: string | null): void {
    if (!id || id.startsWith('usage:')) {
      this.moreNewEvents = true;
      return;
    }
    if (!this.newEvents.has(id))
      this.newEvents = new Set([...this.newEvents, id]);
  }

  private showNewEvents = (): void => {
    this.readEvents();
    this.timeline?.returnToPosition();
  };

  private renderLive(): unknown {
    // An event announced while its page was being read is already listed.
    const shown = this.byCall
      ? this._shownEventIds()
      : new Set(this.timeline?.pager?.rows.map((row) => row.id));
    const n = [...this.newEvents].filter((id) => !shown.has(id)).length;
    const some = n || this.moreNewEvents;
    return html`<div class="live-line" role="status" data-testid="audit-live">
      ${
        some
          ? html`<button @click=${this.showNewEvents}>
              ${n ? n.toLocaleString() + (n === 1 ? ' new event' : ' new events') : 'New events'}
              in this account · Show
            </button>`
          : this.missedEvents
            ? html`Live updates were away. Events may be missing.
                <button @click=${this.showNewEvents}>Refresh</button>`
            : this.socket === ConnectionState.CONNECTED
              ? html`<span class="live-dot" aria-hidden="true"></span> Live. New
                  events are announced here.`
              : html`Not live.
                  <button @click=${this.showNewEvents}>Refresh</button>`
      }
    </div>`;
  }

  /**
   * The audit row a realtime message announces, when it says.
   *
   * The audit writer sends the row id (`audit_log_id`). The gateway's own
   * event for a model request sends the usage id instead, which the audit
   * row of that request carries in `details.api_usage_id`. Other events
   * (agent lifecycle) carry neither and always refresh.
   */
  private _liveEventId(message: unknown): string | null {
    const payload = (
      message as {
        payload?: { audit_log_id?: unknown; api_usage_id?: unknown };
      }
    )?.payload;
    const id = payload?.audit_log_id;
    if (typeof id === 'string' && id) return id;
    const usage = payload?.api_usage_id;
    return typeof usage === 'string' && usage ? `usage:${usage}` : null;
  }

  /** Every audit row id on screen, primary and sub-events, and usage ids. */
  private _shownEventIds(): Set<string> {
    const ids = new Set<string>();
    for (const group of this._groups) {
      ids.add(group.primary_event.id);
      const usage = group.primary_event.details?.api_usage_id;
      if (typeof usage === 'string' && usage) ids.add(`usage:${usage}`);
      for (const sub of group.sub_events) ids.add(sub.id);
    }
    return ids;
  }

  /**
   * The shortest gap between live refreshes: LIVE_REFRESH_MIN_INTERVAL_MS,
   * or a multiple of the last load time when the timeline is slow, so a
   * busy account does not keep a slow read running back to back.
   */
  private _liveRefreshIntervalMs(): number {
    return Math.min(
      LIVE_REFRESH_MAX_INTERVAL_MS,
      Math.max(
        LIVE_REFRESH_MIN_INTERVAL_MS,
        this._lastLoadMs * LIVE_REFRESH_LOAD_FACTOR
      )
    );
  }

  /**
   * Coalesce live events into background refreshes.
   *
   * At most one refresh is in flight. Events that arrive meanwhile mark the
   * list stale, and one trailing refresh runs after it lands. A pending timer
   * is never pushed back, so a steady stream of events still refreshes at
   * least every LIVE_REFRESH_MIN_INTERVAL_MS instead of never. A live refresh
   * keeps the rows on screen: it never shows the spinner.
   */
  private _armLiveRefresh() {
    if (this._liveRefreshInFlight || this._loading) {
      this._liveRefreshStale = true;
      return;
    }
    if (this._refreshTimer !== null) return;
    const sinceLast = Date.now() - this._lastLiveRefreshAt;
    const delay = Math.max(
      LIVE_REFRESH_DEBOUNCE_MS,
      this._liveRefreshIntervalMs() - sinceLast
    );
    this._refreshTimer = window.setTimeout(() => {
      this._refreshTimer = null;
      void this._runLiveRefresh();
    }, delay);
  }

  private async _runLiveRefresh() {
    // Only auto-refresh page 0: paging back through history shouldn't
    // shift under the user's feet when new events arrive.
    if (this._page !== 0 || !this.isConnected) return;
    if (this._loading) {
      this._liveRefreshStale = true;
      return;
    }
    if (this.timeline) {
      this._lastLiveRefreshAt = Date.now();
      if (!this._deepLinkEventId) this.readEvents();
      return;
    }
    this._liveRefreshInFlight = true;
    this._liveRefreshStale = false;
    this._lastLiveRefreshAt = Date.now();
    try {
      await this._loadTimeline({ background: true });
    } finally {
      this._liveRefreshInFlight = false;
    }
    this._flushStaleLiveRefresh();
  }

  /** Run the trailing refresh owed to events seen while a load was busy. */
  private _flushStaleLiveRefresh() {
    const pending = this._pendingLiveIds;
    const unknown = this._pendingLiveUnknown;
    this._pendingLiveIds = new Set();
    this._pendingLiveUnknown = false;
    if (!this._liveRefreshStale || !this.isConnected) return;
    this._liveRefreshStale = false;
    // Every row announced during the load is in its answer already: a
    // second read would return the same page (#1592).
    if (!unknown && pending.size > 0) {
      const shown = this._shownEventIds();
      if ([...pending].every((id) => shown.has(id))) return;
    }
    this._armLiveRefresh();
  }

  // ── Data loading ───────────────────────────────────────────────────

  private async _loadUsers() {
    try {
      const res = await fetchWithAuth(REST_API_PREFIX + '/audit-logs/actors');
      if (res.ok) {
        const data = await res.json();
        this._users = data.users || data || [];
        this._userMap = new Map(this._users.map((u: User) => [u.id, u]));
      }
    } catch (e) {
      console.error('Failed to load users:', e);
    }
  }

  /** The current filters as query parameters, for any window into them. */
  private _timelineParams(skip: number, limit: number): URLSearchParams {
    const params = new URLSearchParams();
    params.set('skip', String(skip));
    params.set('limit', String(limit));
    if (this._actorId) params.set('user_id', this._actorId);
    for (const t of this._eventTypeFilters) {
      if (t === APPROVAL_DECISION_FILTER) {
        for (const action of APPROVAL_DECISION_ACTIONS) {
          params.append('event_type', action);
        }
        continue;
      }
      params.append('event_type', t);
    }
    for (const o of this._outcomeFilters) {
      params.append('outcome', o);
    }
    if (this._outcomeMatchAny && this._outcomeFilters.length > 1) {
      params.set('outcome_match', 'any');
    }
    if (this._toolNameFilter) params.set('tool_name', this._toolNameFilter);
    for (const tool of this._toolFilters) params.append('tool', tool);
    if (this._windowSince && this._windowUntil) {
      params.set('start_date', this._windowSince);
      // The window is half-open; the API's end bound is inclusive.
      params.set(
        'end_date',
        new Date(new Date(this._windowUntil).getTime() - 1).toISOString()
      );
    } else {
      if (this._startDate)
        params.set('start_date', new Date(this._startDate).toISOString());
      if (this._throughDate)
        params.set('end_date', `${this._throughDate}T23:59:59.999999Z`);
    }
    if (this._minCost) params.set('min_cost', this._minCost);
    if (this._maxCost) params.set('max_cost', this._maxCost);
    return params;
  }

  /**
   * Load the current page of the timeline.
   *
   * A foreground load (first visit, filter, page) shows the spinner and wins
   * over anything started before it. A background load (live refresh) keeps
   * the rows on screen and is dropped if a foreground load started after it,
   * since its answer is for filters the reader has already left.
   */
  private async _loadTimeline({
    background = false,
  }: { background?: boolean } = {}) {
    const generation = background
      ? this._timelineGeneration
      : ++this._timelineGeneration;
    if (!background) {
      this._loading = true;
      this._permissionError = null;
      this._loadError = null;
    }
    try {
      const params = this.timeline
        ? this.callParams()
        : this._timelineParams(this._page * this._pageSize, this._pageSize);

      params.set('count_limit', String(AUDIT_COUNT_LIMIT));
      const startedAt = Date.now();
      const res = await fetchWithAuth(
        `${REST_API_PREFIX}/audit-logs/grouped?${params}`,
        background ? { passive: true } : {}
      );
      this._lastLoadMs = Date.now() - startedAt;
      if (generation !== this._timelineGeneration) return;
      if (res.status === 403) {
        this._permissionError = await permissionErrorFromResponse(res);
        this._groups = [];
        this._total = 0;
        this._totalCapped = false;
        return;
      }
      if (!res.ok) {
        // A failed read must never look like an empty audit log. A failed
        // live refresh leaves the rows it would have replaced on screen.
        if (!background) {
          this._loadError = `Couldn't load audit events (HTTP ${res.status}).`;
        }
        return;
      }
      const data: GroupedResponse = await res.json();
      if (generation !== this._timelineGeneration) return;
      // A live refresh used to be a foreground load, which cleared a stale
      // permission or load error. A successful background answer has to do
      // the same, or the error stays up next to the new rows.
      this._permissionError = null;
      this._loadError = null;
      this._groups = data.groups;
      this._total = data.total;
      this._totalCapped = data.total_capped === true;
    } catch (e) {
      console.error('Failed to load timeline:', e);
      if (!background && generation === this._timelineGeneration) {
        this._loadError = "Couldn't load audit events.";
      }
    } finally {
      if (!background && generation === this._timelineGeneration) {
        this._loading = false;
        this._chainReady = true;
      }
    }
    if (generation !== this._timelineGeneration) return;
    if (this._deepLinkPending) {
      await this._resolveDeepLink();
    }
    if (!background) this._flushStaleLiveRefresh();
  }

  // ── Deep link (?event=) ────────────────────────────────────────────

  /** A group is "the event" if the id is its own, its correlation or a sub. */
  private _groupForEvent(id: string, groups: AuditGroup[]): AuditGroup | null {
    return (
      groups.find(
        (group) =>
          group.primary_event.id === id ||
          group.correlation_id === id ||
          group.sub_events.some((sub) => sub.id === id)
      ) || null
    );
  }

  /**
   * Open the event a link asked for, wherever it is.
   *
   * On the page in front of us: expand, scroll, mark. Older than that: fetch
   * the entry to find when it happened, set that day as the
   * date filter and load again, so the event is on the first page and the
   * filter bar says why. Not there at all: one toast, and the page stays a
   * normal audit page rather than an error.
   */
  private async _resolveDeepLink(): Promise<void> {
    const id = this._deepLinkEventId;
    if (!id || !this._deepLinkPending) return;
    const here = this._groupForEvent(id, this._groups);
    if (here) {
      this._deepLinkPending = false;
      this._revealGroup(here);
      return;
    }
    this._deepLinkPending = false;
    const generation = this._timelineGeneration;
    // A linked window must stay intact. Find the matching page inside it.
    if (this._windowSince) {
      const match =
        this._total > this._groups.length ? await this._scanForEvent(id) : null;
      if (generation !== this._timelineGeneration) return;
      if (match) {
        this._page = Math.floor(match.index / this._pageSize);
        this._syncPageLocation();
        await this._loadTimeline();
        if (generation + 1 !== this._timelineGeneration) return;
        const group = this._groupForEvent(id, this._groups);
        if (group) {
          this._revealGroup(group);
          return;
        }
      }
      showToast('Event not in the current range', 'warning');
      return;
    }
    const when = await this._findEventTime(id);
    if (generation !== this._timelineGeneration) return;
    if (!when) {
      showToast('Event not in the current range', 'warning');
      return;
    }
    const day = parseUTCDate(when).toISOString().slice(0, 10);
    this._startDate = day;
    this._throughDate = day;
    this._page = 0;
    this._syncFilterLocation();
    await this._loadTimeline();
    if (generation + 1 !== this._timelineGeneration) return;
    const match = this._groupForEvent(id, this._groups);
    if (match) this._revealGroup(match);
    else {
      showToast('Event not in the current range', 'warning');
    }
  }

  /** Fetch an entry's time, with a bounded timeline fallback for older cores. */
  private async _findEventTime(id: string): Promise<string | null> {
    try {
      const res = await fetchWithAuth(
        `${REST_API_PREFIX}/audit-logs/${encodeURIComponent(id)}`
      );
      if (res.ok) {
        const entry: AuditLog = await res.json();
        return entry.timestamp || null;
      }
      // Older cores return 404; non-UUID correlation ids fail path validation.
      // Other failures, especially permissions, must not fan out into reads.
      const correlationId = res.status === 422 && !this._isUuid(id);
      if (res.status !== 404 && !correlationId) return null;
    } catch (e) {
      console.error('Failed to fetch a linked audit event:', e);
      return null;
    }
    return (await this._scanForEvent(id))?.timestamp ?? null;
  }

  private async _scanForEvent(
    id: string
  ): Promise<{ timestamp: string; index: number } | null> {
    const generation = this._timelineGeneration;
    for (let page = 0; page < DEEP_LINK_PAGES; page += 1) {
      if (generation !== this._timelineGeneration) return null;
      try {
        const params = this._timelineParams(
          page * DEEP_LINK_PAGE_SIZE,
          DEEP_LINK_PAGE_SIZE
        );
        params.set('count_limit', String(AUDIT_COUNT_LIMIT));
        const res = await fetchWithAuth(
          `${REST_API_PREFIX}/audit-logs/grouped?${params}`
        );
        if (!res.ok) return null;
        const data: GroupedResponse = await res.json();
        const groups = data.groups || [];
        const group = this._groupForEvent(id, groups);
        if (group) {
          const sub = group.sub_events.find((each) => each.id === id);
          return {
            timestamp: sub?.timestamp || group.primary_event.timestamp,
            index: page * DEEP_LINK_PAGE_SIZE + groups.indexOf(group),
          };
        }
        if (groups.length < DEEP_LINK_PAGE_SIZE) return null;
      } catch (e) {
        console.error('Failed to look for a linked audit event:', e);
        return null;
      }
    }
    return null;
  }

  /** Expand it, bring it into view, and say which one it was for a moment. */
  private _revealGroup(group: AuditGroup): void {
    const key = this._getGroupKey(group);
    const next = new Set(this._expandedGroups);
    next.add(key);
    this._expandedGroups = next;
    this._highlightedKey = key;
    void this.updateComplete.then(() => {
      const row = this.renderRoot?.querySelector(
        `[data-group-key="${CSS.escape(key)}"]`
      );
      if (!row) return;
      // The head of the row, not its middle: an expanded group runs for
      // several screens, and centring one lands on a field list belonging to
      // a row the operator can no longer see the title of. The offset clears
      // the fixed console header.
      const top =
        row.getBoundingClientRect().top +
        window.scrollY -
        (HEADER_OFFSET_PX + 12);
      window.scrollTo({ top: Math.max(top, 0), behavior: 'smooth' });
    });
    if (this._highlightTimer !== null) {
      window.clearTimeout(this._highlightTimer);
    }
    // Long enough to find with the eye, short enough not to become a state.
    this._highlightTimer = window.setTimeout(() => {
      this._highlightedKey = null;
      this._highlightTimer = null;
    }, 2500);
  }

  /** The link that opens this row for someone else. */
  private _copyRowLink(group: AuditGroup | string): void {
    const url = `${window.location.origin}/console/audit?event=${encodeURIComponent(
      typeof group === 'string' ? group : group.primary_event.id
    )}`;
    void navigator.clipboard?.writeText?.(url);
    showToast('Link copied', 'success');
  }

  private _readFilterLocation(): void {
    const params = new URLSearchParams(window.location.search);
    this._deepLinkEventId = params.get('event');
    this._deepLinkPending = !!this._deepLinkEventId;
    this._actorId = auditActor(params.get('user_id'));
    this._eventTypeFilters = params.getAll('event_type');
    this._outcomeFilters = params.getAll('outcome');
    this._outcomeMatchAny = params.get('outcome_match') === 'any';
    this._toolNameFilter = params.get('tool_name') ?? '';
    this._toolFilters = params.getAll('tool').filter(Boolean);
    const since = validInstant(params.get('since'));
    const until = validInstant(params.get('until'));
    if (since && until && since < until) {
      this._windowSince = since;
      this._windowUntil = until;
      this._startDate = since.slice(0, 10);
      this._throughDate = new Date(new Date(until).getTime() - 1)
        .toISOString()
        .slice(0, 10);
    } else {
      this._windowSince = '';
      this._windowUntil = '';
      this._startDate = validFilterDate(params.get('start_date'));
      // URLs use the next midnight, except legacy same-day selections that
      // stored both dates as the selected day.
      const endBoundary = validFilterDate(params.get('end_date'));
      this._throughDate =
        endBoundary && endBoundary !== this._startDate
          ? shiftUtcDate(endBoundary, -1)
          : endBoundary;
    }
    this._minCost = params.get('min_cost') ?? '';
    this._maxCost = params.get('max_cost') ?? '';
    // A linked page of the timeline opens on that page, at that size.
    const page = Number(params.get('page'));
    this._page = Number.isInteger(page) && page > 1 ? page - 1 : 0;
    const size = Number(params.get('size'));
    if (AUDIT_PAGE_SIZES.includes(size)) this._pageSize = size;
  }

  private _syncPageLocation(): void {
    replaceListFilters({
      page: this._page > 0 ? String(this._page + 1) : null,
      size: this._pageSize !== 25 ? String(this._pageSize) : null,
    });
  }

  private _goToPage(pageIndex: number): void {
    // Past a capped total the last page is unknown: Next is only offered
    // while a page comes back full.
    const next = this._totalCapped
      ? Math.max(0, pageIndex)
      : Math.max(0, Math.min(pageIndex, this._totalPages - 1));
    if (next === this._page) return;
    this._page = next;
    this._syncPageLocation();
    void this._loadTimeline();
  }

  private _setPageSize(pageSize: number): void {
    if (!AUDIT_PAGE_SIZES.includes(pageSize) || pageSize === this._pageSize) {
      return;
    }
    this._pageSize = pageSize;
    this._page = 0;
    writeTablePreferences(AUDIT_LIST_ID, {
      ...(readTablePreferences(AUDIT_LIST_ID) ?? {}),
      pageSize,
    });
    this._syncPageLocation();
    void this._loadTimeline();
  }

  private _onFilterPopState = (): void => {
    if (location.pathname !== '/console/audit') {
      this._timelineGeneration++;
      return;
    }
    if (this.timeline) {
      this.readRecordLocation();
      return;
    }
    this._highlightedKey = null;
    this._expandedGroups = new Set();
    this._cancelToolSearch();
    this._readFilterLocation();
    void this._loadTimeline();
  };

  private _syncFilterLocation(): void {
    replaceListFilters({
      user_id: this._actorId,
      event_type: this._eventTypeFilters,
      outcome: this._outcomeFilters,
      outcome_match: this._outcomeMatchAny ? 'any' : null,
      tool_name: this._toolNameFilter,
      tool: this._toolFilters,
      since: this._windowSince || null,
      until: this._windowUntil || null,
      start_date: this._windowSince ? null : this._startDate,
      end_date:
        !this._windowSince && this._throughDate
          ? shiftUtcDate(this._throughDate, 1)
          : null,
      min_cost: this._minCost,
      max_cost: this._maxCost,
    });
    // Every filter change starts again at page 1, so the page in the address
    // bar is written with the filters: a reload must not restore page 3 of a
    // different query.
    this._syncPageLocation();
  }

  private _applyFilters() {
    if (this.timeline && (this._startDate || this._throughDate))
      this.range = 'custom';
    this._page = 0;
    this._syncFilterLocation();
    this._cancelToolSearch();
    if (this.timeline) {
      this.saveRecordFilters();
      return;
    }
    this._loadTimeline();
  }

  private _cancelToolSearch() {
    if (this._toolSearchTimer !== null) {
      window.clearTimeout(this._toolSearchTimer);
      this._toolSearchTimer = null;
    }
  }

  private _onToolSearchInput(value: string) {
    this._toolNameFilter = value;
    this._cancelToolSearch();
    this._toolSearchTimer = window.setTimeout(() => {
      this._toolSearchTimer = null;
      this._applyFilters();
    }, TOOL_SEARCH_DEBOUNCE_MS);
  }

  /** Whether any filter narrows the timeline, so "no rows" means "no match". */
  private get _hasActiveFilters(): boolean {
    return Boolean(
      this._actorId ||
      this._eventTypeFilters.length ||
      this._outcomeFilters.length ||
      this._toolNameFilter ||
      this._toolFilters.length ||
      this._windowSince ||
      this._startDate ||
      this._throughDate ||
      this._minCost ||
      this._maxCost
    );
  }

  private _clearFilters() {
    this._cancelToolSearch();
    this._actorId = '';
    this._eventTypeFilters = [];
    this._outcomeFilters = [];
    this._outcomeMatchAny = false;
    this._toolNameFilter = '';
    this._toolFilters = [];
    this._windowSince = '';
    this._windowUntil = '';
    this._startDate = '';
    this._throughDate = '';
    this._minCost = '';
    this._maxCost = '';
    this._page = 0;
    this._syncFilterLocation();
    if (this.timeline) {
      this.extra = Object.fromEntries(
        Object.keys(this.extra).map((key) => [key, ''])
      );
      this.range = '24h';
      this.saveRecordFilters();
      return;
    }
    this._loadTimeline();
  }

  // ── Helpers ────────────────────────────────────────────────────────

  private _getGroupKey(group: AuditGroup): string {
    return group.correlation_id || group.primary_event.id;
  }

  private _toggleGroup(key: string) {
    const next = new Set(this._expandedGroups);
    if (next.has(key)) {
      next.delete(key);
    } else {
      next.add(key);
    }
    this._expandedGroups = next;
  }

  private _getUserDisplay(userId: string | null): string {
    if (!userId) return 'System';
    const u = this._userMap.get(userId);
    return memberName(u) || userId.slice(0, 8);
  }

  private _upstreamLabel(details: Record<string, unknown> | null): string {
    const identity = details?.upstream_identity as
      Record<string, unknown> | undefined;
    if (!identity) return '';
    if (typeof identity.source === 'string') {
      const sources: Record<string, string> = {
        shared: 'Shared',
        member: 'Member',
        agent_owned: 'Agent',
        key_owned: 'API key',
        assigned_member: 'Assigned member',
        none: 'None',
      };
      const name = Object.prototype.hasOwnProperty.call(
        sources,
        identity.source
      )
        ? sources[identity.source]
        : '';
      if (name) {
        const owner =
          typeof identity.owner_id === 'string'
            ? identity.source === 'member' ||
              identity.source === 'assigned_member'
              ? this._getUserDisplay(identity.owner_id)
              : identity.owner_id.slice(0, 8)
            : '';
        const assignment =
          typeof identity.assignment_id === 'string'
            ? 'assignment ' + identity.assignment_id.slice(0, 8)
            : '';
        const reason =
          typeof identity.state === 'string'
            ? identity.state.replace(/_/g, ' ')
            : '';
        const method =
          identity.credential_kind === 'key' &&
          (identity.source === 'agent_owned' || identity.source === 'key_owned')
            ? 'Dedicated API key'
            : '';
        return [name, owner, method, assignment, reason]
          .filter(Boolean)
          .join(' · ');
      }
    }
    if (identity.mode === 'member' && typeof identity.user_id === 'string')
      return this._getUserDisplay(identity.user_id);
    if (
      identity.mode === 'service' &&
      typeof identity.connection_id === 'string'
    )
      return 'Service ' + identity.connection_id.slice(0, 8);
    if (identity.mode === 'per_member')
      return (
        'None' +
        (typeof identity.state === 'string'
          ? ' · ' + identity.state.replace(/_/g, ' ')
          : '')
      );
    return '';
  }

  private _formatTimestamp(ts: string): string {
    const d = parseUTCDate(ts);
    const now = new Date();
    const diff = now.getTime() - d.getTime();
    if (diff < 60000) return 'just now';
    if (diff < 3600000) return `${Math.floor(diff / 60000)}m ago`;
    if (diff < 86400000) return `${Math.floor(diff / 3600000)}h ago`;
    return d.toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  }

  private _formatFullTimestamp(ts: string): string {
    return parseUTCDate(ts).toLocaleString();
  }

  /** The agent an event recorded. The other identities are people and keys. */
  private agentOf(details: AuditLog['details']): string | null {
    const kind = details?.runtime_principal_type;
    return (
      details?.managed_agent_name ||
      (kind && !['user', 'api_key', 'mcp_oauth'].includes(kind)
        ? details?.runtime_principal_name
        : null) ||
      null
    );
  }

  private _formatActorLabel(event: AuditLog | SubEvent): string {
    const client = oauthCaller(
      event.details,
      'user_id' in event && event.user_id
        ? memberName(this._userMap.get(event.user_id))
        : null
    );
    if (client) return client;
    if (event.details?.runtime_principal_name && event.action === 'tool_call') {
      return event.details.runtime_principal_name;
    }
    const person =
      'user_id' in event ? this._getUserDisplay(event.user_id) : 'System';
    const actor =
      person === 'System' ? (this.agentOf(event.details) ?? person) : person;
    const apiKeyName = event.details?.api_key_name;
    if (apiKeyName) {
      return actor === 'System'
        ? `API token ${apiKeyName}`
        : `${actor} via ${apiKeyName}`;
    }
    return actor;
  }

  private _getEventCost(details: Record<string, any> | null): number | null {
    if (!details || details.estimated_cost == null) return null;
    const value = Number(details.estimated_cost);
    return Number.isFinite(value) ? value : null;
  }

  private _getEventTokens(details: Record<string, any> | null): number | null {
    if (!details) return null;
    if (details.total_tokens != null) {
      const value = Number(details.total_tokens);
      return Number.isFinite(value) ? value : null;
    }
    const prompt = Number(details.prompt_tokens || 0);
    const completion = Number(details.completion_tokens || 0);
    const total = prompt + completion;
    return total > 0 ? total : null;
  }

  private _renderEventCostTokens(details: Record<string, any> | null) {
    const tokens = this._getEventTokens(details);
    const cost = this._getEventCost(details);
    if (tokens == null && cost == null) return nothing;
    return html`
      ${
        tokens != null
          ? html`<span class="event-cost">${tokens.toLocaleString()} tok</span>`
          : nothing
      }
      ${
        cost != null
          ? html`<span class="event-cost"
              >${html`<span title=${formatUsdExact(cost)}>${formatUsd(cost)}</span>`}</span
            >`
          : nothing
      }
    `;
  }

  private _hasExpandableDetails(details: Record<string, any> | null): boolean {
    if (!details) return false;
    return Object.keys(details).some(
      (key) =>
        ![
          'tool_name',
          'duration_ms',
          'execution_time_ms',
          'decision',
          'event',
        ].includes(key)
    );
  }

  private _formatDetailValue(value: unknown): string {
    if (value == null) return '';
    if (typeof value === 'string') return value;
    if (typeof value === 'number' || typeof value === 'boolean')
      return String(value);
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }

  private _prettyDetailLabel(key: string): string {
    return visibleLine(
      key.replace(/_/g, ' ').replace(/\b\w/g, (char) => char.toUpperCase())
    );
  }

  private _renderDetailItem(label: string, value: unknown) {
    const rendered = this._formatDetailValue(value);
    if (!rendered) return nothing;
    return html`
      <div class="detail-item">
        <span class="detail-label">${label}</span>
        <span class="detail-value">${visibleText(rendered)}</span>
      </div>
    `;
  }

  /** Console route for the ids the audit log records, where one exists. */
  private _detailIdHref(key: string, id: string): string | null {
    const value = encodeURIComponent(id);
    switch (key) {
      case 'runtime_session_id':
        return consoleHref(`/console/runtime-sessions?sessionId=${value}`);
      case 'flow_execution_id':
      case 'execution_id':
        return consoleHref(`/console/flows/executions/${value}`);
      case 'flow_id':
        return `/console/flows/${value}`;
      case 'approval_id':
        return consoleHref(`/console/approval/${value}`);
      default:
        return null;
    }
  }

  private _isUuid(value: unknown): value is string {
    return (
      typeof value === 'string' &&
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
        value
      )
    );
  }

  private async _copyDetailId(id: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(id);
      showToast('Id copied', 'success');
    } catch {
      showToast('Could not copy the id', 'danger');
    }
  }

  /**
   * One id in the expanded event.
   *
   * The same UUID used to be printed four times at full length as plain
   * text, which is 144 characters of noise and no way to reach the thing it
   * names. It now shows its first 8 characters, links to the session,
   * execution, flow or approval when the key says which, and copies in full
   * on request; the full value stays in the title.
   */
  private _renderIdDetail(key: string, label: string, id: string) {
    const href = this._detailIdHref(key, id);
    const short = id.slice(0, 8);
    return html`
      <div class="detail-item">
        <span class="detail-label">${label}</span>
        <span class="detail-value id-value">
          ${
            href
              ? html`<a href=${href} title=${id}>${short}</a>`
              : html`<span title=${id}>${short}</span>`
          }
          <sl-icon-button
            class="copy-id"
            name="clipboard"
            label="Copy ${label.toLowerCase()}"
            @click=${() => this._copyDetailId(id)}
          ></sl-icon-button>
        </span>
      </div>
    `;
  }

  /**
   * Plain sentence for a require-approval result a native check did not apply.
   */
  private _notAppliedReasonSentence(reason: unknown): string {
    switch (reason) {
      case 'legacy_tool_approval_not_applied_to_native_checks':
        return 'the tool approval route is not applied to native checks';
      case 'rule_source_not_agent':
        return 'the rule is not for native agent tools';
      case 'rule_source_not_mcp':
        return 'the rule is not for MCP tools';
      default:
        return typeof reason === 'string' && reason
          ? reason.replace(/_/g, ' ')
          : '';
    }
  }

  /**
   * How to say that the stored decision is allow and an evaluated
   * require-approval result was not applied. Empty when this row is the
   * decision that took effect.
   */
  private _evaluatedDecisionNote(
    details: Record<string, unknown> | null | undefined
  ): string {
    if (!details || details.evaluated_decision !== 'require_approval') {
      return '';
    }
    const reason = this._notAppliedReasonSentence(details.not_applied_reason);
    if (reason) return `evaluated as approval required; ${reason}`;
    return 'evaluated as approval required, and that result was not applied';
  }

  /** An id field gets the id treatment; everything else is printed. */
  private _renderDetailField(key: string, value: unknown) {
    if (key === 'evaluated_decision') {
      const shown =
        value === 'require_approval'
          ? 'Approval required'
          : String(value ?? '');
      return this._renderDetailItem('Evaluated decision', shown);
    }
    if (key === 'not_applied_reason') {
      const sentence = this._notAppliedReasonSentence(value);
      const shown = sentence
        ? sentence.charAt(0).toUpperCase() + sentence.slice(1)
        : String(value ?? '');
      return this._renderDetailItem('Not applied because', shown);
    }
    const label = this._prettyDetailLabel(key);
    return this._isUuid(value)
      ? this._renderIdDetail(key, label, value)
      : this._renderDetailItem(label, value);
  }

  private _renderJsonDetail(label: string, value: unknown) {
    if (value == null) return nothing;
    let rendered = '';
    try {
      rendered =
        typeof value === 'string'
          ? value
          : JSON.stringify(value, null, 2) || '';
    } catch {
      rendered = String(value);
    }
    if (!rendered) return nothing;
    return html`
      <div class="detail-block">
        <span class="detail-label">${label}</span>
        <pre class="detail-json">${visibleText(rendered)}</pre>
      </div>
    `;
  }

  private _renderEventDetails(
    details: Record<string, any> | null,
    action: unknown = nothing
  ) {
    if (action === nothing && !this._hasExpandableDetails(details))
      return nothing;
    details ??= {};
    const upstream = this._upstreamLabel(details);
    const preferredKeys = [
      'api_key_name',
      'api_key_id',
      'runtime_session_id',
      'session_reference',
      'session_source_type',
      'session_source_id',
      'runtime_principal_name',
      'runtime_principal_type',
      'runtime_principal_id',
      'flow_execution_id',
      'flow_id',
      'api_usage_id',
      'endpoint',
      'endpoint_kind',
      'status_code',
      'requested_model',
      'model_alias',
      'provider_name',
      'gateway_provider',
      'auth_subject_type',
      'upstream_request_id',
      'gateway_attempt',
      'is_retry',
      'retry_of_api_usage_id',
      'request_fingerprint',
      'prompt_tokens',
      'completion_tokens',
      'total_tokens',
      'estimated_cost',
      'error_type',
      'error_detail',
      'approval_workflow_id',
      'approval_id',
      'reason',
      'timeout_seconds',
      'condition_matched',
      'correlation_id',
      'execution_id',
      'rule_description',
      'evaluated_decision',
      'not_applied_reason',
      'permission',
      'config_type',
      'method',
      'failure_reason',
      'resource_type',
      'resource_id',
      // Approval-notification fan-out
      'channel',
      'recipient_count',
      'sent_count',
      'failed_count',
      'skipped_count',
      // Post-approval execution outcome
      'duration_ms',
      'error',
    ];
    const renderedKeys = new Set<string>();
    const preferredItems = preferredKeys
      .filter((key) => details[key] != null && details[key] !== '')
      .map((key) => {
        renderedKeys.add(key);
        return this._renderDetailField(key, details[key]);
      });
    const remainingItems = Object.entries(details)
      .filter(
        ([key, value]) =>
          !renderedKeys.has(key) &&
          value != null &&
          typeof value !== 'object' &&
          !['tool_name', 'tool_args_redacted', 'decision', 'event'].includes(
            key
          )
      )
      .map(([key, value]) => this._renderDetailField(key, value));

    // Render recipient list as a small chip cluster when present.
    const recipientChips =
      Array.isArray(details.recipient_user_ids) &&
      details.recipient_user_ids.length > 0
        ? html`
            <div class="detail-block">
              <span class="detail-label">Recipients</span>
              <div class="recipient-chips">
                ${details.recipient_user_ids
                  .slice(0, 12)
                  .map(
                    (uid: string) => html`
                      <sl-tag size="small" variant="neutral"
                        >${this._getUserDisplay(uid)}</sl-tag
                      >
                    `
                  )}
                ${
                  details.recipient_user_ids.length > 12
                    ? html`<sl-tag size="small" variant="neutral"
                        >+${details.recipient_user_ids.length - 12} more</sl-tag
                      >`
                    : nothing
                }
              </div>
            </div>
          `
        : nothing;

    return html`
      <div class="event-details">
        ${upstream ? this._renderDetailItem('Upstream identity', upstream) : nothing}
        ${
          details.runtime_session_id
            ? html`
                <div class="detail-block">
                  <span class="detail-label">Session observer</span>
                  <a
                    class="detail-value"
                    href=${consoleHref(
                      `/console/runtime-sessions?sessionId=${encodeURIComponent(
                        details.runtime_session_id
                      )}`
                    )}
                  >
                    Open replay, costs, and optimization suggestions
                  </a>
                </div>
              `
            : nothing
        }
        ${preferredItems} ${remainingItems} ${recipientChips}
        ${
          Array.isArray(details.sql_inspection?.statements)
            ? html`<div class="detail-block">
                <span class="detail-label">Statements</span>
                ${sqlStatements(details.sql_inspection)}
              </div>`
            : nothing
        }
        ${
          Array.isArray(details.code_inspection?.requests)
            ? html`<div class="detail-block">
                <span class="detail-label">Requests</span>
                ${requestOutline(details.code_inspection)}
              </div>`
            : nothing
        }
        ${
          details.tool_args &&
          typeof details.tool_args === 'object' &&
          !Array.isArray(details.tool_args)
            ? html`<div class="detail-block">
                <span class="detail-label">Arguments</span>
                <approval-request-content
                  .args=${visibleApprovalArguments(details.tool_args)}
                  .inspection=${details.sql_inspection ?? details.code_inspection}
                ></approval-request-content>
              </div>`
            : this._renderJsonDetail('Arguments', details.tool_args)
        }
        ${this._renderJsonDetail('Result preview', details.result_preview)}
        ${this._renderJsonDetail('Budget', details.budget)}
        ${this._renderJsonDetail('New Value', details.new_value)}
        ${this._renderJsonDetail('Old Value', details.old_value)}
        ${action === nothing ? nothing : html`<div class="detail-value">${action}</div>`}
      </div>
    `;
  }

  private _getOutcomeBadge(outcome: string): {
    variant: string;
    label: string;
  } {
    switch (outcome) {
      case 'allow':
      case 'executed':
        return { variant: 'success', label: 'Allowed' };
      case 'approved':
      case 'declined':
      case 'expired':
        // The Approvals page's words and colours for the same outcomes.
        return {
          variant: approvalStatusVariant(outcome),
          label: approvalStatusLabel(outcome),
        };
      case 'deny':
        return { variant: 'danger', label: 'Blocked by rule' };
      case 'require_approval':
        return { variant: 'warning', label: 'Approval required' };
      case 'created':
        return { variant: 'success', label: 'Created' };
      case 'updated':
        return { variant: 'primary', label: 'Updated' };
      case 'failed':
      case 'failure':
        return { variant: 'danger', label: 'Failed' };
      case 'upstream_error':
        return { variant: 'danger', label: 'Upstream error' };
      case 'pending_approval':
        // The shared pending treatment (neutral), as on Approvals (#2814).
        return {
          variant: approvalStatusVariant('pending'),
          label: 'Approval pending',
        };
      case 'budget_denied':
        return { variant: 'danger', label: 'Budget denied' };
      case 'model_not_allowed':
        return { variant: 'danger', label: 'Model not allowed' };
      case 'success':
        return { variant: 'success', label: 'Success' };
      case 'denied':
        return { variant: 'danger', label: 'Blocked' };
      case 'sent':
        return { variant: 'success', label: 'Sent' };
      case 'partial':
        return { variant: 'warning', label: 'Partial' };
      case 'no_devices':
        return { variant: 'neutral', label: 'Not delivered' };
      case 'not_configured':
        return { variant: 'neutral', label: 'Not configured' };
      case 'skipped':
        return { variant: 'neutral', label: 'Skipped' };
      default:
        return { variant: 'neutral', label: outcome };
    }
  }

  private _getActionIcon(action: string): string {
    if (action === 'tool_call') return 'terminal';
    if (action === 'model_gateway_request') return 'cpu';
    if (action.startsWith('policy_')) return 'shield-check';
    if (action === 'approval_notification_sent') return 'send';
    if (action === 'approval_tool_executed') return 'play-circle';
    if (action.startsWith('approval_')) return 'person-check';
    if (action === 'authentication') return 'key';
    if (action === 'configuration_change') return 'gear';
    if (action === 'permission_check') return 'lock';
    if (action.startsWith('runtime_session_')) return 'activity';
    if (action.startsWith('role_')) return 'people';
    return 'info-circle';
  }

  private _formatChannelLabel(channel: string | undefined | null): string {
    if (!channel) return 'channel';
    const map: Record<string, string> = {
      email: 'Email',
      mobile_push: 'Mobile push',
      slack: 'Slack',
      mattermost: 'Mattermost',
      webhook: 'Webhook',
    };
    return map[channel] || channel;
  }

  private _formatRecipientNames(userIds: string[] | undefined): string {
    if (!userIds || userIds.length === 0) return '';
    const names = userIds
      .slice(0, 3)
      .map((id) => this._getUserDisplay(id))
      .join(', ');
    return userIds.length > 3 ? `${names} +${userIds.length - 3} more` : names;
  }

  private _getSubEventLabel(sub: SubEvent): string {
    const d = sub.details || {};
    switch (sub.action) {
      case 'policy_allow': {
        const note = this._evaluatedDecisionNote(d);
        if (note) return `Rule: Allow — ${note}`;
        return `Rule: Allow${d.rule_description ? ` — ${d.rule_description}` : ''}`;
      }
      case 'policy_deny':
        return `Rule: Deny${d.rule_description ? ` — ${d.rule_description}` : ''}`;
      case 'policy_require_approval': {
        if (d.rule_description === 'Rule matched: true')
          return 'Every call requires approval.';
        const desc = d.rule_description?.includes('Rule matched: None')
          ? 'Default Rule'
          : d.rule_description;
        return `Rule: require approval${desc ? ` — ${desc}` : ''}`;
      }
      case 'approval_created': {
        const timeout = d.timeout_seconds
          ? ` (timeout: ${Math.round(d.timeout_seconds / 60)}min)`
          : '';
        return `Approval requested${d.tool_name ? ` for ${callLabel(d)}` : ''}${timeout}`;
      }
      case 'approval_approved':
        return `Approved${d.approver_id ? ` by ${this._getUserDisplay(d.approver_id)}` : ''}${d.reason ? ` — ${d.reason}` : ''}`;
      case 'approval_denied':
        return `Denied${d.approver_id ? ` by ${this._getUserDisplay(d.approver_id)}` : ''}${d.reason ? ` — ${d.reason}` : ''}`;
      case 'approval_expired':
        return d.asked_locally
          ? 'Not answered in Preloop'
          : 'Approval not answered';
      case 'approval_escalated':
        return `Escalated${d.escalation_reason ? ` — ${d.escalation_reason}` : ''}`;
      case 'approval_notification_sent': {
        const channel = this._formatChannelLabel(d.channel);
        const recipients = this._formatRecipientNames(d.recipient_user_ids);
        const sent = typeof d.sent_count === 'number' ? d.sent_count : null;
        const failed = typeof d.failed_count === 'number' ? d.failed_count : 0;
        const skipped =
          typeof d.skipped_count === 'number' ? d.skipped_count : 0;
        if (sub.status === 'no_devices') {
          const reason =
            d.channel === 'mobile_push' ? ' (no registered devices)' : '';
          return `${channel} notification not delivered${reason}`;
        }
        if (sub.status === 'not_configured')
          return `${channel} notification not sent: no mail server is configured`;
        if (sub.status === 'failed' || sub.status === 'skipped') {
          return `${channel} notification ${sub.status}${d.error ? ` (${d.error})` : ''}`;
        }
        if (sub.status === 'scheduled')
          return `${channel} notification scheduled`;
        let summary = `Notified via ${channel}`;
        if (sent !== null) {
          summary += `: ${sent} sent`;
          if (failed) summary += `, ${failed} failed`;
          if (skipped) summary += `, ${skipped} skipped`;
        }
        if (recipients) summary += ` (${recipients})`;
        return summary;
      }
      case 'approval_tool_executed': {
        const tn = d.tool_name ? ` ${callLabel(d)}` : '';
        if (sub.status === 'failed') {
          return `Tool${tn} execution failed${d.error ? ` — ${d.error}` : ''}`;
        }
        return `Tool${tn} executed successfully`;
      }
      case 'runtime_session_created':
        return 'Runtime session started';
      case 'runtime_session_updated':
        return 'Runtime session updated';
      case 'runtime_session_ended':
        return 'Runtime session ended';
      default:
        return humaniseAction(sub.action.replace(/\./g, ' '));
    }
  }

  private _policyToolName(event: AuditLog): string {
    return callLabel(event.details || {}, event.resource_id || 'unknown tool');
  }

  private _getPrimaryLabel(event: AuditLog): string {
    switch (event.action) {
      case 'plan_step_handed_off':
      case 'plan_step_handed_back':
      case 'plan_step_skipped':
      case 'plan_step_restored':
      case 'console_outcome_chosen':
      case 'console_outcome_removed': {
        const resource = event.resource_id;
        const subject =
          event.resource_type === 'console_plan_step' && resource
            ? TEAM_STEPS[resource]?.title
            : event.resource_type === 'console_outcome'
              ? OUTCOME_CARDS.find((card) => card.choice === resource)?.title
              : undefined;
        return [humaniseAction(event.action), subject]
          .filter(Boolean)
          .join(' · ');
      }
      case 'tool_call':
        return callLabel(
          event.details || {},
          event.resource_id || 'Unknown tool'
        );
      case 'policy_deny':
        return `Blocked by rule: ${this._policyToolName(event)}`;
      case 'policy_require_approval':
        return `Approval required: ${this._policyToolName(event)}`;
      case 'policy_allow':
        return `Allowed by rule: ${this._policyToolName(event)}`;
      case 'approval_notification_sent':
        return this._getSubEventLabel(event);
      case 'pull_request_opened':
        return `Pull request opened: ${event.resource_id || 'unknown'}`;
      case 'authentication':
        return `Login: ${(event.user_id && memberName(this._userMap.get(event.user_id))) || chosenUsername(event.details?.username) || 'unknown'}`;
      case 'configuration_change': {
        if (
          event.resource_type === 'fleet_finding' &&
          event.details?.rule === 'unapproved_extension'
        ) {
          const title = fleetFindingTitle({
            rule: event.details.rule,
            evidence: event.details.evidence,
            title: 'Extension finding',
          });
          const states: Record<string, string> = {
            open: 'Finding open',
            resolved: 'Finding resolved',
            unknown: 'Finding unknown',
            suppressed: 'Finding suppressed',
          };
          return `${title} · ${states[event.details.state] || 'Finding updated'}`;
        }
        const ct = event.details?.config_type || event.resource_id || 'unknown';
        const act = String(event.details?.action || 'changed').replace(
          /_/g,
          ' '
        );
        const labels: Record<string, string> = {
          mcp_server: 'MCP Server',
          tool_configuration: 'Tool',
          tool_rule: 'Tool Rule',
          approval_workflow: 'Approval Route',
          tracker: 'Tracker',
          flow: 'Flow',
          policy: 'Policy file',
        };
        const pretty = labels[ct] || ct;
        const name = event.details?.new_value
          ? typeof event.details.new_value === 'object'
            ? event.details.new_value.name
            : ''
          : event.details?.old_value &&
              typeof event.details.old_value === 'object'
            ? event.details.old_value.name
            : '';
        return `${pretty} ${act}${name ? `: ${name}` : ''}`;
      }
      case 'query':
        return 'Session content search';
      case 'user.login':
      case 'auth.login.succeeded':
        return 'User signed in';
      case 'sso.login.succeeded':
        return 'User signed in with SSO';
      case 'audit_chain_verified':
        return 'Audit integrity verified';
      case 'permission_check':
        return `Permission: ${event.details?.permission || event.resource_id || 'check'}`;
      case 'runtime_session_created':
        return 'Runtime session started';
      case 'runtime_session_updated':
        return 'Runtime session updated';
      case 'runtime_session_ended':
        return 'Runtime session ended';
      case 'stopped_key_refused':
        return `Refused a stopped key: ${event.details?.key_name || 'unknown key'}`;
      case 'model_gateway_request': {
        const modelLabel =
          event.details?.requested_model ||
          event.details?.model_alias ||
          event.resource_id ||
          'request';
        const providerLabel =
          event.details?.gateway_provider ||
          event.details?.provider_name ||
          'Gateway';
        if (event.status === 'budget_denied') {
          const refusal =
            gatewayOutcome(event.status, event.details) === 'model_not_allowed'
              ? 'model not allowed'
              : 'budget denied';
          return `${providerLabel} ${refusal}: ${modelLabel}`;
        }
        if (event.status === 'success' || event.status === 'executed') {
          return `${providerLabel} request succeeded: ${modelLabel}`;
        }
        return `${providerLabel} request failed: ${modelLabel}`;
      }
      case 'role_assigned':
        return `Role assigned: ${event.details?.role || ''}`;
      case 'role_removed':
        return `Role removed: ${event.details?.role || ''}`;
      case 'account.member.sign_in_reset': {
        const member = this._getUserDisplay(
          event.details?.target_user_id || event.resource_id
        );
        const reason =
          typeof event.details?.reason === 'string' ? event.details.reason : '';
        return `Sign-in reset for ${member}${reason ? `: ${reason}` : ''}`;
      }
      default:
        // Sentence case with acronyms kept ("API key created"), dotted
        // types read word by word, as the Overview feed words them.
        return humaniseAction(event.action.replace(/\./g, ' '));
    }
  }

  private _getArgsSummary(details: Record<string, any> | null): string {
    if (
      !details?.tool_args ||
      typeof details.tool_args !== 'object' ||
      Array.isArray(details.tool_args)
    )
      return '';
    const args = visibleApprovalArguments(
      details.tool_args as Record<string, unknown>
    );
    const entries = Object.entries(args);
    if (entries.length === 0) return '';
    const parts = entries.slice(0, 3).map(([k, v]) => {
      const vs = typeof v === 'string' ? v : JSON.stringify(v);
      return `${k}=${vs.length > 30 ? vs.slice(0, 30) + '…' : vs}`;
    });
    if (entries.length > 3) parts.push('…');
    return parts.join(', ');
  }

  private _canExpandGroup(group: AuditGroup): boolean {
    return (
      group.sub_events.length > 0 ||
      this._hasExpandableDetails(group.primary_event.details) ||
      !!this.ruleSession(group.primary_event)
    );
  }

  // ── Pagination ─────────────────────────────────────────────────────

  private get _totalPages(): number {
    return Math.max(1, Math.ceil(this._total / this._pageSize));
  }

  // ── Render ─────────────────────────────────────────────────────────

  /**
   * The event count for the page meta.
   *
   * Audit accounts reach six figures quickly and the header is one line, so
   * anything over a thousand is compacted: 56321 reads as "56.3K".
   */
  private _formatEventCount(value: number): string {
    if (!Number.isFinite(value) || value < 1000) {
      return String(Math.max(0, Math.trunc(value || 0)));
    }
    return new Intl.NumberFormat('en-US', {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(value);
  }

  render() {
    if (this.refused)
      return html`<permission-denied
        required-permission="view_audit_logs"
      ></permission-denied>`;
    if (this.timeline === undefined) return nothing;
    if (this.timeline) return this.renderRecords();
    return html`
      <view-header
        headerText="Audit timeline"
        description="The permanent record of governed activity: tool calls, approvals, and rule decisions, with outcomes and timestamps."
        width="wide"
      >
        <span slot="meta" class="header-meta">
          ${this._formatEventCount(this._total)}${this._totalCapped ? '+' : ''}
          events
          <span class="separator" aria-hidden="true">·</span>
          <sl-tooltip content="Live updates over websocket">
            <span
              class="live-indicator ${this._livePulse ? 'pulsing' : ''}"
              aria-label="Realtime updates active"
            >
              <span class="live-dot"></span>
              <span class="live-label">LIVE</span>
            </span>
          </sl-tooltip>
        </span>
        <div slot="main-column">
          <sl-tooltip
            content="Agents, tools, MCP servers, models, providers and runner hosts, with owners and attached rules. Feeds a DORA Art. 8 inventory and Art. 28 register."
          >
            <sl-button
              size="small"
              ?loading=${this._exporting === 'assets'}
              @click=${() => this._downloadExport('assets')}
            >
              <sl-icon slot="prefix" name="download"></sl-icon>
              Asset register
            </sl-button>
          </sl-tooltip>

          <sl-tooltip
            content="Downloads a CSV of failures, halts, denies and budget stops. Uses the UTC dates only (30 days without a start date). Classification under DORA Art. 17 stays with your firm."
          >
            <sl-button
              size="small"
              ?loading=${this._exporting === 'incidents'}
              @click=${() => this._downloadExport('incidents')}
            >
              <sl-icon slot="prefix" name="download"></sl-icon>
              Incident candidates
            </sl-button>
          </sl-tooltip>
        </div>
      </view-header>
      <div class="column-layout wide">
        <div class="main-column audit-view" style="padding-top: 0;">
          ${
            this._permissionError
              ? html`<permission-denied
                  required-permission=${
                    this._permissionError.requiredPermission ||
                    'view_audit_logs'
                  }
                  message=${this._permissionError.message}
                ></permission-denied>`
              : html`
                  ${
                    this._chainReady
                      ? html`<audit-integrity-strip></audit-integrity-strip>`
                      : nothing
                  }
                  ${this._renderFilterBar()} ${this._renderLinkedScope()}
                  ${
                    this._loading
                      ? html`<div class="loading">
                          <sl-spinner style="font-size: 2rem;"></sl-spinner>
                        </div>`
                      : this._loadError
                        ? html`<table-state
                            kind="error"
                            class="load-error"
                            data-testid="audit-load-error"
                            heading="Could not load audit events"
                            message=${this._loadError}
                          >
                            <sl-button
                              size="small"
                              @click=${() => void this._loadTimeline()}
                            >
                              <sl-icon
                                slot="prefix"
                                name="arrow-clockwise"
                              ></sl-icon>
                              Retry
                            </sl-button>
                          </table-state>`
                        : this._groups.length === 0
                          ? this._hasActiveFilters
                            ? html`<table-state
                                class="empty-state"
                                kind="no-results"
                                heading="No events match these filters."
                              >
                                <sl-button
                                  size="small"
                                  @click=${this._clearFilters}
                                  >Clear filters</sl-button
                                >
                              </table-state>`
                            : html`<table-state
                                class="empty-state"
                                kind="empty"
                                icon="shield-check"
                                heading="No audit events yet"
                                message="Governed tool calls, approvals, and rule decisions are recorded here as your agents work."
                              ></table-state>`
                          : html`
                              <div class="timeline">
                                ${this._groups.map((g) => this._renderGroup(g))}
                              </div>
                              ${this._renderPagination()}
                            `
                  }
                `
          }
        </div>
      </div>
    `;
  }

  // ── DORA exports (#561) ────────────────────────────────────────────

  /**
   * Download one of the two DORA exports as CSV.
   *
   * The incident export inherits the timeline's date filter, so the file is
   * the period the reader is already looking at. With no filter set the
   * server picks its own default window rather than the console guessing
   * one, so the API and the CLI agree on what "no period" means.
   */
  private async _downloadExport(kind: 'assets' | 'incidents') {
    if (this._exporting) return;
    this._exporting = kind;
    try {
      const params = new URLSearchParams({
        format: 'csv',
        include_manifest: 'false',
      });
      let path = REST_API_PREFIX + '/exports/asset-register';
      if (kind === 'incidents') {
        path = REST_API_PREFIX + '/exports/incident-candidates';
        if (this._startDate) params.set('from', this._startDate);
        if (this._throughDate)
          params.set('to', shiftUtcDate(this._throughDate, 1));
      }
      const response = await fetchWithAuth(`${path}?${params.toString()}`);
      if (!response.ok) {
        let detail = `Export failed (${response.status})`;
        try {
          const body = await response.json();
          if (body?.detail) detail = body.detail;
        } catch {
          // Non-JSON error body: the status line is all we can report.
        }
        throw new Error(detail);
      }
      const filename =
        this._filenameFromDisposition(
          response.headers.get('content-disposition')
        ) ||
        (kind === 'assets'
          ? 'preloop-asset-register.csv'
          : 'preloop-incident-candidates.csv');
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      window.URL.revokeObjectURL(url);
      // The digest travels with the file. Showing it here means the person
      // who took the export can quote it without opening a terminal.
      const digest = response.headers.get('x-preloop-export-sha256') || '';
      showToast(
        digest
          ? `${filename} downloaded (sha256 ${digest.slice(0, 12)}…)`
          : `${filename} downloaded`,
        'success'
      );
    } catch (err: any) {
      showToast(err?.message || 'Export failed', 'danger');
    } finally {
      this._exporting = null;
    }
  }

  /** Pull the server's filename out of a Content-Disposition header. */
  private _filenameFromDisposition(header: string | null): string | null {
    if (!header) return null;
    const match = /filename="?([^";]+)"?/i.exec(header);
    return match ? match[1] : null;
  }

  /** The days in the inputs replace the exact window they were showing. */
  private _dropExactWindow(): void {
    this._windowSince = '';
    this._windowUntil = '';
  }

  /**
   * The filters a link set that the bar has no control for: the exact
   * actor, window and exact tools. Each is a removable tag, so the page says
   * what it is narrowed to.
   */
  private _renderLinkedScope() {
    if (!this._actorId && !this._windowSince && this._toolFilters.length === 0)
      return nothing;
    const when = (iso: string) =>
      new Date(iso).toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    return html`<div class="linked-scope" data-testid="audit-linked-scope">
      ${
        this._actorId
          ? html`<sl-tag
              size="small"
              removable
              data-testid="audit-actor-tag"
              @sl-remove=${() => {
                this._actorId = '';
                this._applyFilters();
              }}
              >Actor: ${this._getUserDisplay(this._actorId)}</sl-tag
            >`
          : nothing
      }
      ${
        this._windowSince
          ? html`<sl-tag
              size="small"
              removable
              data-testid="audit-window-tag"
              @sl-remove=${() => {
                this._dropExactWindow();
                this._startDate = '';
                this._throughDate = '';
                this._applyFilters();
              }}
              >From ${when(this._windowSince)} to
              ${when(this._windowUntil)}</sl-tag
            >`
          : nothing
      }
      ${
        this._toolFilters.length
          ? html`<sl-tag
              size="small"
              removable
              data-testid="audit-tools-tag"
              title=${visibleLine(this._toolFilters.join(', '))}
              @sl-remove=${() => {
                this._toolFilters = [];
                this._applyFilters();
              }}
              >Tools: ${visibleLine(this._toolFilters.join(', '))}</sl-tag
            >`
          : nothing
      }
    </div>`;
  }

  private _renderFilterBar() {
    return html`
      <div class="filter-bar">
        <sl-input
          label="Tool"
          placeholder="Search tool name…"
          size="small"
          clearable
          .value=${this._toolNameFilter}
          @sl-input=${(e: Event) =>
            this._onToolSearchInput((e.target as HTMLInputElement).value)}
          @sl-clear=${() => {
            this._toolNameFilter = '';
            this._applyFilters();
          }}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter') this._applyFilters();
          }}
        >
          <sl-icon name="search" slot="prefix"></sl-icon>
        </sl-input>

        <sl-select
          label="Event type"
          placeholder="Any event type"
          size="small"
          clearable
          multiple
          max-options-visible="2"
          .value=${this._eventTypeFilters}
          @sl-change=${(e: Event) => {
            const sel = e.target as any;
            this._eventTypeFilters = Array.isArray(sel.value)
              ? sel.value
              : sel.value
                ? [sel.value]
                : [];
            this._applyFilters();
          }}
        >
          ${EVENT_TYPE_OPTIONS.map(
            (opt) => html`
              <sl-option value=${opt.value}>${opt.label}</sl-option>
            `
          )}
        </sl-select>

        <sl-select
          label="Outcome"
          placeholder="Any outcome"
          size="small"
          clearable
          multiple
          max-options-visible="2"
          help-text=${
            this._outcomeMatchAny && this._outcomeFilters.length > 1
              ? 'Rows with any of these'
              : ''
          }
          .value=${this._outcomeFilters}
          @sl-change=${(e: Event) => {
            const sel = e.target as any;
            this._outcomeFilters = Array.isArray(sel.value)
              ? sel.value
              : sel.value
                ? [sel.value]
                : [];
            this._applyFilters();
          }}
        >
          ${OUTCOME_OPTIONS.map(
            (opt) => html`
              <sl-option value=${opt.value}>${opt.label}</sl-option>
            `
          )}
        </sl-select>

        <sl-input
          type="date"
          size="small"
          label="From date (UTC)"
          .value=${this._startDate}
          @sl-change=${(e: Event) => {
            this._startDate = (e.target as HTMLInputElement).value;
            this._dropExactWindow();
            this._applyFilters();
          }}
        ></sl-input>

        <sl-input
          type="date"
          size="small"
          label="Through date (UTC)"
          .value=${this._throughDate}
          @sl-change=${(e: Event) => {
            this._throughDate = (e.target as HTMLInputElement).value;
            this._dropExactWindow();
            this._applyFilters();
          }}
        ></sl-input>

        <sl-input
          type="number"
          size="small"
          label="Min cost ($)"
          placeholder="0.00"
          min="0"
          step="0.0001"
          .value=${this._minCost}
          @sl-input=${(e: Event) => {
            this._minCost = (e.target as HTMLInputElement).value;
          }}
          @sl-change=${() => this._applyFilters()}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter') this._applyFilters();
          }}
        ></sl-input>

        <sl-input
          type="number"
          size="small"
          label="Max cost ($)"
          placeholder="Any"
          min="0"
          step="0.0001"
          .value=${this._maxCost}
          @sl-input=${(e: Event) => {
            this._maxCost = (e.target as HTMLInputElement).value;
          }}
          @sl-change=${() => this._applyFilters()}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter') this._applyFilters();
          }}
        ></sl-input>

        ${
          this._hasActiveFilters
            ? html`<sl-button
                size="small"
                variant="text"
                @click=${this._clearFilters}
                >Clear</sl-button
              >`
            : nothing
        }
      </div>
    `;
  }

  /**
   * Sealed or unsealed, only when the row already carries chain_seq.
   * A missing field is not the same as an unsealed row.
   */
  private _renderSeal(event: AuditLog) {
    if (!Object.prototype.hasOwnProperty.call(event, 'chain_seq')) {
      return nothing;
    }
    const sealed = event.chain_seq != null;
    const title = sealed
      ? 'Sealed into the hash chain. This shows the row was not edited after sealing. It does not show the row was true when written.'
      : 'Written, not sealed yet. Sealing runs behind the write.';
    return html`<span class="seal-mark" title=${title} data-testid="seal-mark"
      >${sealed ? `Sealed ${event.chain_seq}` : 'Unsealed'}</span
    >`;
  }

  /**
   * Who decided a tool call's approval and how long it waited, for the
   * row itself: "approved by Jane Doe after 1m 42s", "not answered after 5m".
   * Empty when the call needed no approval or is still waiting.
   */
  private _approvalPhrase(group: AuditGroup): string {
    const created = group.sub_events.find(
      (sub) => sub.action === 'approval_created'
    );
    const resolved = group.sub_events.find(
      (sub) =>
        sub.action === 'approval_approved' ||
        sub.action === 'approval_denied' ||
        sub.action === 'approval_expired'
    );
    if (!resolved) return '';
    const waited =
      created?.timestamp && resolved.timestamp
        ? formatCallDuration(
            parseUTCDate(resolved.timestamp).getTime() -
              parseUTCDate(created.timestamp).getTime()
          )
        : '';
    const after = waited ? ` after ${waited}` : '';
    if (resolved.details?.auto_approved_reason === 'question_default') {
      return `no answer, default applied${after}`;
    }
    if (resolved.details?.auto_approved_reason === 'timeout') {
      return `automatically approved at timeout${after}`;
    }
    if (resolved.action === 'approval_expired') {
      return resolved.details?.asked_locally
        ? `not answered in Preloop${after}`
        : `not answered${after}`;
    }
    const who = resolved.details?.approver_id
      ? ` by ${this._getUserDisplay(resolved.details.approver_id)}`
      : '';
    const verb =
      resolved.action === 'approval_approved' ? 'approved' : 'denied';
    return `${verb}${who}${after}`;
  }

  /** The rule that matched and who decided, under the call's own line. */
  private renderWhy(group: AuditGroup): unknown {
    const policy = group.sub_events.find((sub) =>
      sub.action.startsWith('policy_')
    );
    const rule = policy?.details?.rule_description;
    // An old call may have no recorded rule, which is not "no rule matched".
    const none =
      /Rule matched: None|No specific rule matched|No access rules defined/;
    const words = [
      typeof rule !== 'string' || !rule
        ? ''
        : policy?.action === 'policy_require_approval' &&
            rule === 'Rule matched: true'
          ? 'Every call requires approval'
          : none.test(rule)
            ? 'No rule matched'
            : `Rule: ${rule}`,
      this._approvalPhrase(group),
    ].filter(Boolean);
    if (!words.length) return nothing;
    return html`<span class="why approval-phrase"
      >${visibleLine(words.join(' · '))}</span
    >`;
  }

  private _renderGroup(group: AuditGroup) {
    const key = this._getGroupKey(group);
    const expanded = this._expandedGroups.has(key);
    const event = group.primary_event;
    const hasSubs = group.sub_events.length > 0;
    const canExpand = this._canExpandGroup(group);
    const asked = group.sub_events.find(
      (sub) => sub.action === 'approval_expired' && sub.details?.asked_locally
    );
    const badge =
      group.outcome === 'expired' &&
      (asked || group.primary_event.details?.asked_locally)
        ? { variant: 'neutral', label: 'Not answered in Preloop' }
        : this._getOutcomeBadge(gatewayOutcome(group.outcome, event.details));
    const isToolCall = event.action === 'tool_call';
    const hasAmountSummary = Boolean(event.amount_summary?.length);
    const actor = this._formatActorLabel(event);
    const upstream =
      this._upstreamLabel(event.details) ||
      group.sub_events
        .map((sub) => this._upstreamLabel(sub.details))
        .find(Boolean);
    const argsSummary = isToolCall
      ? visibleLine(
          event.amount_summary?.join(', ') ||
            this._getArgsSummary(event.details)
        )
      : '';
    const execTime =
      event.details?.execution_time_ms ?? event.details?.duration_ms;

    return html`
      <div
        class="timeline-group ${isToolCall ? 'tool-call' : 'standalone'} ${
          this._highlightedKey === key ? 'linked' : ''
        }"
        data-group-key=${key}
      >
        <div
          class="primary-row ${canExpand ? 'has-subs' : ''}"
          @click=${() => canExpand && this._toggleGroup(key)}
        >
          <div class="row-left">
            <sl-icon
              name=${this._getActionIcon(event.action)}
              class="action-icon"
            ></sl-icon>
            <span class="primary-label"
              >${visibleLine(this._getPrimaryLabel(event))}</span
            >
            ${upstream ? html`<span class="upstream" title=${upstream}>Upstream · ${upstream}</span>` : nothing}
            ${this.timeline && isToolCall ? this.renderWhy(group) : nothing}
            ${
              !this.timeline && isToolCall && this._approvalPhrase(group)
                ? html`<span class="approval-phrase"
                    >${this._approvalPhrase(group)}</span
                  >`
                : nothing
            }
            ${
              argsSummary
                ? html`<span
                    class="args-summary ${hasAmountSummary ? 'amount-summary' : ''}"
                    title=${argsSummary}
                    >${argsSummary}</span
                  >`
                : nothing
            }
          </div>
          <div class="row-right">
            ${this._renderEventCostTokens(event.details)}
            ${
              execTime != null
                ? html`<span class="exec-time" title=${`${execTime} ms`}
                    >${formatCallDuration(Number(execTime))}</span
                  >`
                : nothing
            }
            ${this._renderSeal(event)}
            <sl-badge class="status-chip" variant=${badge.variant} pill
              >${badge.label}</sl-badge
            >
            <span
              class="user-name ${event.details?.runtime_principal_type === 'mcp_oauth' ? 'oauth-actor' : ''}"
              title=${actor}
              >${actor}</span
            >
            <sl-tooltip content=${this._formatFullTimestamp(event.timestamp)}>
              <span class="timestamp"
                >${this._formatTimestamp(event.timestamp)}</span
              >
            </sl-tooltip>
            <sl-tooltip content="Copy a link to this event">
              <button
                class="copy-link"
                type="button"
                aria-label="Copy link to this event"
                @click=${(e: Event) => {
                  e.stopPropagation();
                  this._copyRowLink(group);
                }}
              >
                <sl-icon name="link-45deg"></sl-icon>
              </button>
            </sl-tooltip>
            ${
              // The row stays clickable for the mouse. This button is the
              // keyboard and screen-reader way in: a whole-row role=button
              // would nest the copy-link button inside another button.
              canExpand
                ? html`<button
                    type="button"
                    class="expand-toggle"
                    aria-expanded=${expanded ? 'true' : 'false'}
                    aria-label=${`Details for ${this._getPrimaryLabel(event)}`}
                    @click=${(e: Event) => {
                      e.stopPropagation();
                      this._toggleGroup(key);
                    }}
                  >
                    <sl-icon
                      name=${expanded ? 'chevron-up' : 'chevron-down'}
                      class="expand-icon"
                      aria-hidden="true"
                    ></sl-icon>
                  </button>`
                : html`<span class="expand-spacer"></span>`
            }
          </div>
        </div>

        ${disclose(
          expanded,
          () => html`
            ${hasSubs && isToolCall ? this._renderStorySummary(group) : nothing}
            ${this._renderEventDetails(event.details, this.ruleAction(event))}
            ${
              hasSubs
                ? html`
                    <div class="sub-events">
                      ${group.sub_events.map((sub) =>
                        this._renderSubEvent(
                          sub,
                          event.details?.runtime_principal_type ===
                            'mcp_oauth' && event.details.runtime_principal_name
                            ? actor
                            : null
                        )
                      )}
                    </div>
                  `
                : nothing
            }
          `
        )}
      </div>
    `;
  }

  private _renderStorySummary(group: AuditGroup) {
    if (!group.sub_events.length) return nothing;

    const toolName = callLabel(
      group.primary_event.details || {},
      group.primary_event.resource_id || 'a tool'
    );
    const primary = group.primary_event;
    const caller =
      primary.details?.runtime_principal_type === 'mcp_oauth'
        ? this._formatActorLabel(primary)
        : primary.details?.runtime_principal_name;
    let story = `${caller || 'The agent'} requested the ${toolName} tool. `;

    let policySubevent = null;
    let approvalSubevent = null;
    let approvalResolutionSubevent = null;
    let escalationSubevent = null;
    const notificationSubevents: SubEvent[] = [];
    let executionSubevent: SubEvent | null = null;

    for (const sub of group.sub_events) {
      if (sub.action.startsWith('policy_')) policySubevent = sub;
      else if (sub.action === 'approval_created') approvalSubevent = sub;
      else if (sub.action === 'approval_escalated') escalationSubevent = sub;
      else if (
        sub.action === 'approval_approved' ||
        sub.action === 'approval_denied' ||
        sub.action === 'approval_expired'
      ) {
        approvalResolutionSubevent = sub;
      } else if (
        sub.action === 'approval_notification_sent' &&
        ['sent', 'partial'].includes(sub.status) &&
        sub.details?.sent_count !== 0
      ) {
        notificationSubevents.push(sub);
      } else if (sub.action === 'approval_tool_executed') {
        executionSubevent = sub;
      }
    }

    if (policySubevent) {
      const rd = policySubevent.details?.rule_description;
      const isNone =
        rd &&
        (rd.includes('Rule matched: None') ||
          rd.includes('No specific rule matched') ||
          rd.includes('No access rules defined'));
      const ruleDesc = isNone ? 'Default rule' : rd || 'Rule';

      if (policySubevent.action === 'policy_allow') {
        const note = this._evaluatedDecisionNote(policySubevent.details);
        story += note
          ? `The check allowed the command (${note}). `
          : `${ruleDesc} automatically allowed the request. `;
      } else if (policySubevent.action === 'policy_deny') {
        story += `${ruleDesc} denied the request. `;
      } else if (policySubevent.action === 'policy_require_approval') {
        story +=
          rd === 'Rule matched: true'
            ? 'Every call requires approval. '
            : `${ruleDesc} required approval. `;
      }
    }

    if (approvalSubevent) {
      story += `An approval request was created. `;

      if (notificationSubevents.length > 0) {
        const channelSummaries = notificationSubevents
          .map((n) => {
            const channelLabel = this._formatChannelLabel(n.details?.channel);
            const sent =
              typeof n.details?.sent_count === 'number'
                ? n.details.sent_count
                : null;
            return sent !== null
              ? `${channelLabel.toLowerCase()} (${sent})`
              : channelLabel.toLowerCase();
          })
          .join(', ');
        const totalRecipients = new Set<string>();
        for (const n of notificationSubevents) {
          const ids = n.details?.recipient_user_ids;
          if (Array.isArray(ids)) {
            for (const uid of ids) totalRecipients.add(uid);
          }
        }
        if (totalRecipients.size > 0) {
          const names = this._formatRecipientNames(Array.from(totalRecipients));
          story += `Approvers ${names} were notified via ${channelSummaries}. `;
        } else {
          story += `Approvers were notified via ${channelSummaries}. `;
        }
      }

      if (escalationSubevent) {
        story += `The request was later escalated. `;
      }
      if (approvalResolutionSubevent) {
        const u = approvalResolutionSubevent.details?.approver_id
          ? this._getUserDisplay(approvalResolutionSubevent.details.approver_id)
          : 'A user';
        if (approvalResolutionSubevent.action === 'approval_approved') {
          story +=
            approvalResolutionSubevent.details?.auto_approved_reason ===
            'timeout'
              ? 'Preloop automatically approved it at timeout. '
              : approvalResolutionSubevent.details?.auto_approved_reason ===
                  'question_default'
                ? 'Nobody answered in time, so the default was applied. '
                : `${u} approved it. `;
        } else if (approvalResolutionSubevent.action === 'approval_denied') {
          story += `${u} denied it`;
          if (approvalResolutionSubevent.details?.reason) {
            story += ` — "${approvalResolutionSubevent.details.reason}"`;
          }
          story += '. ';
        } else if (approvalResolutionSubevent.action === 'approval_expired') {
          story += approvalResolutionSubevent.details?.asked_locally
            ? `Nobody answered in Preloop. ${localPromptAsker(approvalResolutionSubevent.details.asked_locally_by)} `
            : `Nobody answered the approval request in time. `;
        }
      } else {
        story += `It is currently pending approval. `;
      }
    }

    if (executionSubevent) {
      // Async-poll path emits a dedicated execution sub-event with full
      // outcome information — prefer this over the generic group outcome.
      if (executionSubevent.status === 'executed') {
        story += `The tool then ran successfully`;
        const dur = executionSubevent.details?.duration_ms;
        if (typeof dur === 'number') story += ` in ${formatCallDuration(dur)}`;
        story += '.';
      } else if (executionSubevent.status === 'failed') {
        const err = executionSubevent.details?.error;
        story += this._endSentence(
          `The tool then failed${err ? ` — ${err}` : ''}`
        );
      } else if (executionSubevent.status === 'upstream_error') {
        const err = executionSubevent.details?.error;
        story += this._endSentence(
          `The upstream server then returned an error${err ? `: ${err}` : ''}`
        );
      }
    } else if (
      group.outcome === 'upstream_error' ||
      group.outcome === 'failed' ||
      (group.outcome === 'declined' && !approvalResolutionSubevent)
    ) {
      story += this._toolCallFailureStory(group);
    } else if (
      group.outcome === 'success' ||
      group.outcome === 'executed' ||
      group.outcome === 'allow'
    ) {
      if (
        !approvalSubevent ||
        approvalResolutionSubevent?.action === 'approval_approved' ||
        !policySubevent ||
        policySubevent.action === 'policy_allow'
      ) {
        story += `The tool was successfully executed.`;
      }
    }

    return html`
      <div
        class="story-summary"
        style="padding: 12px 16px; background: var(--sl-color-neutral-50); border-radius: var(--sl-border-radius-medium); font-size: var(--sl-font-size-small); color: var(--sl-color-neutral-700); margin-bottom: 12px; border: 1px solid var(--sl-color-neutral-200);"
      >
        <sl-icon
          name="book"
          style="margin-right: 6px; color: var(--console-meta-color);"
        ></sl-icon>
        <strong>Summary:</strong> ${visibleLine(story)}
      </div>
    `;
  }

  private _endSentence(text: string): string {
    const trimmed = text.trimEnd();
    return /[.!?…]$/.test(trimmed) ? trimmed : trimmed + '.';
  }

  private _toolCallFailureStory(group: AuditGroup): string {
    const details = group.primary_event.details || {};
    const code = details.error_code ? ` (${details.error_code})` : '';
    const reason = details.error_reason ? `: ${details.error_reason}` : '';
    if (group.outcome === 'upstream_error') {
      return this._endSentence(
        `The upstream server returned an error${code}${reason}`
      );
    }
    if (group.outcome === 'declined') {
      return this._endSentence(
        `The call was denied and nothing was forwarded${reason}`
      );
    }
    return this._endSentence(`The tool call failed${code}${reason}`);
  }

  private _renderSubEvent(sub: SubEvent, client: string | null) {
    const actor =
      client &&
      isRequestAction(sub.action) &&
      (!sub.details?.runtime_principal_type ||
        sub.details.runtime_principal_type === 'mcp_oauth')
        ? client
        : this._formatActorLabel(sub);
    const badge = this._getOutcomeBadge(sub.status);
    return html`
      <div class="sub-event-row">
        <div class="connector"></div>
        <sl-icon
          name=${this._getActionIcon(sub.action)}
          class="sub-icon"
        ></sl-icon>
        <div class="sub-content">
          <div class="sub-main-row">
            <span class="sub-label"
              >${visibleLine(this._getSubEventLabel(sub))}</span
            >
            ${
              sub.details?.condition_matched
                ? html`<code class="condition-code"
                    >${visibleText(sub.details.condition_matched)}</code
                  >`
                : nothing
            }
            <span class="sub-spacer"></span>
            ${this._renderEventCostTokens(sub.details)}
            <sl-badge
              class="status-chip"
              variant=${badge.variant}
              pill
              size="small"
              >${badge.label}</sl-badge
            >
            <span class="sub-actor">${actor}</span>
            <sl-tooltip content=${this._formatFullTimestamp(sub.timestamp)}>
              <span class="sub-timestamp"
                >${this._formatTimestamp(sub.timestamp)}</span
              >
            </sl-tooltip>
          </div>
          ${this._renderEventDetails(sub.details)}
        </div>
      </div>
    `;
  }

  private _renderPagination() {
    return html`<table-pagination
      class="pagination"
      page-index=${this._page}
      page-size=${this._pageSize}
      .pageSizes=${AUDIT_PAGE_SIZES}
      .total=${this._totalCapped ? null : this._total}
      page-rows=${this._groups.length}
      ?has-next=${this._totalCapped && this._groups.length === this._pageSize}
      ?loading=${this._loading}
      noun=${this.timeline ? 'entries' : 'events'}
      @page-change=${(event: CustomEvent) =>
        this._goToPage(event.detail.pageIndex)}
      @page-size-change=${(event: CustomEvent) =>
        this._setPageSize(event.detail.pageSize)}
    ></table-pagination>`;
  }

  // ── Styles ─────────────────────────────────────────────────────────

  static styles = [
    recordStyles,
    reducedMotionStyles,
    unsafeCSS(consoleStyles),
    css`
      /* No page geometry here: the shell owns the width and the side inset
         (styles/console-styles.css, "The page box"). */
      :host {
        display: block;
      }

      /* ── Header ─────────────────────────────── */
      .page-header {
        display: flex;
        align-items: center;
        gap: 0.75rem;
        margin-bottom: 1rem;
      }
      .page-header h2 {
        margin: 0;
        font-size: 1.25rem;
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }
      /* ── Live indicator ───────────────────── */
      /* Page meta reads as one line: "56.3K events · LIVE", title first. */
      .header-meta {
        display: inline-flex;
        align-items: center;
        gap: 0.4rem;
        white-space: nowrap;
      }

      /* Meta colour, not hairline: a middot painted at hairline weight is
         invisible and the meta reads "56.3K events LIVE". */
      .header-meta .separator {
        color: var(--console-meta-color);
      }

      .records-page .timeline-group .row-left {
        flex-wrap: wrap;
      }
      .records-page .why {
        order: 1;
        flex: 1 0 100%;
        white-space: normal;
      }
      .records-page .primary-row button {
        display: grid;
        place-items: center;
        min-width: var(--hit, 32px);
        padding: 0;
        border: 0;
        background: none;
      }
      .records-page .table-pagination,
      .records-page .pagination {
        padding-inline: var(--sl-spacing-medium);
      }

      .live-line {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-height: var(--target, 32px);
        margin-block-end: var(--sl-spacing-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .live-line .live-dot {
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-success-500);
      }
      .live-indicator {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        font-size: 0.65rem;
        font-weight: 600;
        letter-spacing: 0.05em;
        color: var(--console-meta-color);
        padding: 2px 6px;
        border-radius: 999px;
        background: var(--sl-color-neutral-100);
        transition:
          background 0.2s ease,
          color 0.2s ease;
      }
      .live-indicator .live-dot {
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: var(--sl-color-success-500);
        box-shadow: 0 0 0 0 rgba(45, 196, 113, 0);
        transition: box-shadow 0.2s ease;
      }
      .live-indicator.pulsing {
        background: var(--sl-color-success-100);
        color: var(--sl-color-success-700);
      }
      .live-indicator.pulsing .live-dot {
        animation: live-pulse 1.4s ease-out;
      }
      @keyframes live-pulse {
        0% {
          box-shadow: 0 0 0 0 rgba(45, 196, 113, 0.6);
        }
        100% {
          box-shadow: 0 0 0 10px rgba(45, 196, 113, 0);
        }
      }

      /* ── Recipient chips ──────────────────── */
      .recipient-chips {
        display: flex;
        flex-wrap: wrap;
        gap: 4px;
        margin-top: 4px;
      }

      .total-badge {
        font-size: 0.75rem;
        color: var(--console-meta-color);
        background: var(--sl-color-neutral-100);
        padding: 0.15rem 0.5rem;
        border-radius: 999px;
      }

      /* ── Filter bar ────────────────────────── */
      /* Seven controls on one line at 1440: a proportional grid keeps
         "Max $" out of a second row, and the fields keep their order. */
      .linked-scope {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-x-small);
      }

      .linked-scope sl-tag::part(base) {
        max-width: 100%;
      }

      .linked-scope sl-tag::part(content) {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      .filter-bar {
        display: grid;
        grid-template-columns:
          minmax(0, 1.5fr) minmax(0, 1.2fr) minmax(0, 1.2fr) minmax(0, 1fr)
          minmax(0, 1fr) minmax(0, 0.7fr) minmax(0, 0.7fr);
        align-items: center;
        gap: 0.5rem;
        margin-bottom: 1rem;
      }
      /* The pane beside the guidance is narrower than the classic page, so
         a field wraps before its value is cut. */
      .records-page .filter-bar {
        grid-template-columns: repeat(
          auto-fit,
          minmax(min(100%, 9.25rem), 1fr)
        );
        align-items: end;
      }
      .records-page .record-fields {
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
      }
      /* While filters are open the results need the width; the guidance waits
         below them. */
      .records-page .record-grid.filtering {
        grid-template-columns: minmax(0, 1fr);
      }
      .filter-bar sl-input,
      .filter-bar sl-select {
        min-width: 0;
      }
      /* Every filter is named (a native date box shows no placeholder, so
         the date fields looked identical); keep the names small. */
      .filter-bar sl-input::part(form-control-label),
      .filter-bar sl-select::part(form-control-label) {
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
        margin-bottom: 2px;
      }
      /* Clear takes its own row rather than an eighth column. */
      .filter-bar sl-button {
        grid-column: 1 / -1;
        justify-self: start;
      }

      /* ── Loading / Empty ────────────────────── */
      .loading {
        display: flex;
        justify-content: center;
        padding: 3rem 0;
      }
      /* The error panel keeps the breathing room the old alert had. */
      table-state.load-error {
        margin: 1rem 0;
      }

      /* ── Timeline ──────────────────────────── */
      .timeline {
        display: flex;
        flex-direction: column;
      }

      /* ── Group ─────────────────────────────── */
      /* No coloured left rule: the outcome lives in the pill, and forty green
         rules read as a wall of paint (DESIGN.md "Red lives in the pill"). */
      /* A hairline row, not a white box per event (DESIGN.md "Surfaces":
         what separates rows is a hairline). The hover tint is transient. */
      .timeline-group {
        border-bottom: 1px solid var(--console-hairline);
      }
      .timeline-group.standalone {
        opacity: 0.8;
      }
      .timeline-group:hover {
        background: var(--console-hover-tint);
      }

      /* The row a link asked for, said once. A tint and a ring for a couple
         of seconds; after that it is an ordinary row, because "the one you
         followed" is not a state worth keeping on screen. */
      .timeline-group.linked {
        background: color-mix(
          in srgb,
          var(--sl-color-primary-500) 10%,
          transparent
        );
        box-shadow: 0 0 0 1px var(--sl-color-primary-400);
      }

      .copy-link {
        background: none;
        border: none;
        color: var(--console-meta-color);
        cursor: pointer;
        display: inline-flex;
        font-size: 0.85rem;
        padding: 2px;
      }

      .copy-link:hover {
        color: var(--console-link-color);
      }

      /* ── Primary row ───────────────────────── */
      .primary-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        padding: 0.5rem 0.75rem;
        gap: 0.5rem;
        min-height: 40px;
      }
      .primary-row.has-subs {
        cursor: pointer;
      }
      .primary-row.has-subs:hover {
        background: var(--sl-color-neutral-50);
      }

      .row-left {
        display: flex;
        align-items: center;
        gap: 0.5rem;
        flex: 1;
        min-width: 0;
        overflow: hidden;
      }
      .row-right {
        display: flex;
        align-items: center;
        gap: 0.5rem;
        flex-shrink: 0;
      }

      .action-icon {
        font-size: 1rem;
        color: var(--console-meta-color);
        flex-shrink: 0;
      }
      .primary-label {
        font-weight: 600;
        font-size: 0.85rem;
        color: var(--sl-color-neutral-900);
        white-space: nowrap;
      }
      .approval-phrase {
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      .args-summary {
        font-size: 0.75rem;
        color: var(--console-meta-color);
        font-family: var(--sl-font-mono);
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
        max-width: 300px;
      }

      .exec-time {
        font-size: 0.7rem;
        color: var(--console-meta-color);
        font-family: var(--sl-font-mono);
      }
      .event-cost {
        font-size: 0.7rem;
        color: var(--console-meta-color);
        font-family: var(--sl-font-mono);
        white-space: nowrap;
      }
      .user-name {
        font-size: 0.75rem;
        color: var(--sl-color-neutral-600);
        max-width: 100px;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .upstream {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .oauth-actor {
        max-width: min(38ch, 50vw);
      }
      .timestamp {
        font-size: 0.7rem;
        color: var(--console-meta-color);
        white-space: nowrap;
      }
      .expand-icon {
        font-size: 0.9rem;
        color: var(--console-meta-color);
      }
      .expand-toggle {
        background: none;
        border: none;
        cursor: pointer;
        display: inline-flex;
        padding: 0;
        color: inherit;
        border-radius: var(--sl-border-radius-small);
      }
      .expand-toggle:focus-visible,
      .copy-link:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }
      .expand-spacer {
        width: 0.9rem;
      }

      .event-details {
        display: grid;
        gap: 0.5rem;
        padding: 0 0.75rem 0.75rem 2.25rem;
        border-top: 1px solid var(--sl-color-neutral-100);
        background: var(--sl-color-neutral-50);
      }
      .detail-item,
      .detail-block {
        display: flex;
        flex-direction: column;
        gap: 0.15rem;
      }
      .detail-label {
        font-size: 0.68rem;
        color: var(--console-meta-color);
        text-transform: uppercase;
        letter-spacing: 0.04em;
      }
      .detail-value {
        font-size: 0.78rem;
        color: var(--sl-color-neutral-700);
        word-break: break-word;
      }
      .detail-value a {
        color: var(--console-link-color);
        text-decoration: none;
      }
      .detail-value a:hover,
      .detail-value a:focus-visible {
        text-decoration: underline;
      }
      .id-value {
        align-items: center;
        display: flex;
        font-family: var(--sl-font-mono, monospace);
        gap: 0.25rem;
      }
      .copy-id::part(base) {
        padding: 0;
        font-size: 0.78rem;
        color: var(--console-meta-color);
      }
      .detail-json {
        margin: 0;
        padding: 0.5rem;
        background: var(--sl-color-neutral-0);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: 6px;
        font-size: 0.72rem;
        overflow-x: auto;
      }

      /* ── Sub-events ────────────────────────── */
      .sub-events {
        padding: 0 0 0.4rem 0;
      }

      .sub-event-row {
        display: flex;
        align-items: center;
        gap: 0.4rem;
        padding: 0.25rem 0.75rem 0.25rem 1.5rem;
        font-size: 0.78rem;
        color: var(--sl-color-neutral-600);
        position: relative;
        align-items: flex-start;
      }

      .connector {
        position: absolute;
        left: 1rem;
        top: 0;
        bottom: 0;
        width: 1px;
        background: var(--sl-color-neutral-200);
      }
      .sub-event-row:last-child .connector {
        bottom: 50%;
      }

      .sub-icon {
        font-size: 0.8rem;
        color: var(--console-meta-color);
        flex-shrink: 0;
        z-index: 1;
      }
      .sub-label {
        flex-shrink: 1;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .sub-content {
        display: flex;
        flex: 1;
        flex-direction: column;
        gap: 0.35rem;
        min-width: 0;
      }
      .sub-main-row {
        display: flex;
        align-items: center;
        gap: 0.4rem;
        min-width: 0;
      }
      .condition-code {
        font-size: 0.7rem;
        background: var(--sl-color-neutral-100);
        padding: 0.1rem 0.35rem;
        border-radius: 3px;
        color: var(--sl-color-neutral-700);
        white-space: nowrap;
        flex-shrink: 0;
      }
      .sub-spacer {
        flex: 1;
      }
      .sub-actor {
        font-size: 0.68rem;
        color: var(--console-meta-color);
        max-width: 170px;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .sub-timestamp {
        font-size: 0.65rem;
        color: var(--console-meta-color);
        white-space: nowrap;
      }

      /* ── Responsive ────────────────────────── */
      @media (max-width: 768px) {
        .primary-row {
          flex-wrap: wrap;
        }
        .args-summary:not(.amount-summary) {
          display: none;
        }
        .row-left:has(.amount-summary) {
          flex-wrap: wrap;
        }
        .row-right {
          width: 100%;
          justify-content: flex-end;
          margin-top: 0.25rem;
        }
        .event-details {
          padding-left: 1rem;
        }
        /* Phone: one field per row, each the full width of the bar. The old
           rule left the date inputs at their fixed width and centred them,
           which put ~250px of gap between From and To at 390px. */
        .filter-bar {
          grid-template-columns: minmax(0, 1fr);
        }
        .filter-bar sl-input,
        .filter-bar sl-select {
          width: 100%;
          max-width: 100%;
          min-width: 0;
        }
        .sub-main-row {
          flex-wrap: wrap;
        }
        .sub-actor {
          max-width: 100%;
        }
      }
    `,
    pageFrameStyles,
  ];
}
