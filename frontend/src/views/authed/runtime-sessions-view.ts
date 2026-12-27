import { showToast } from '../../components/confirm-dialog';
import { confirmEndSession } from '../../components/session-end';
import { disclose } from '../../console-motion';
import { Router } from '../../router';
import { SessionsRoute } from './sessions-route';
import { SessionCostAccess } from '../../controllers/session-cost-access';
import { consoleHref } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
import { gatewayOutcome } from '../../utils/outcome-label';
import { takeSessionSearch } from '../../utils/session-search-context';
import { historyStateForNavigation } from '../../utils/in-app-history';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '../../components/flow-conversation-list';
import { stripBillingHeader } from '../../utils/session-subject';
import { measureSession } from '../../utils/session-timing';
import { randomUuid } from '../../utils/random-uuid';
import { ConsoleStatus } from '../../controllers/console-status';
import { formatRelativeTime, parseUTCDate } from '../../utils/date';
import { AGENT_KIND_PRESENTATION } from '../../utils/agent-kinds';
import { validFilterDate } from '../../utils/list-filter-url';
import { agentStateChip } from '../../utils/agent-status';
import { LitElement, html, css, unsafeCSS, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import {
  ARTIFACT_KIND_LABELS as ARTIFACT_GROUP_LABELS,
  type ArtifactKindGroup,
} from '../../utils/session-artifacts';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../components/view-header.ts';
import './worker-results-view';
import '../../components/run-investigation';
import '../../components/legal-hold-control';
import '../../components/json-tree.ts';
import '../../components/list-toolbar.ts';
import '../../components/preloop-session-observer.ts';
import '../../components/token-figures.ts';
import '../../components/session-embedding-settings.ts';
import '../../components/new-runner-session-dialog';
import { sessionTree } from '../../utils/session-tree';
import { openTalkWindow } from '../../utils/talk-window';
import {
  normalizeObservedSession,
  sessionCostWithheld,
  withoutCostMetadata,
  WITHHELD_SESSION_COST,
} from '../../utils/session-observer';
import {
  getAccountRuntimeSessionDetail,
  getAccountRuntimeSessions,
  getEntitlements,
  getFeatures,
  getFlowExecutionGatewayEvents,
  getRunners,
  getRuntimeSessionGatewayEvents,
  getAccountRuntimeSessionActivityTimeline,
  getAccountRuntimeSessionInteractions,
  findRuntimeSessions,
  type RuntimeSessionDetailParams,
  type RuntimeSessionInteractionsParams,
  type RuntimeSessionListParams,
  type RunnerRecord,
  type RunnerSessionStarted,
} from '../../api';
import type {
  AccountGatewayUsageSearchResponse,
  AccountRuntimeSessionDetailResponse,
  FlowGatewayConversationPreviewMessage,
  FlowGatewayEvent,
  FlowGatewayEventPayload,
  AccountRuntimeSessionListResponse,
  GatewayUsageSearchResultItem,
  RuntimeSessionActivityItem,
  RuntimeSessionModelUsage,
  RuntimeSessionSummary,
  SessionSearchResponse,
  SessionSearchArtifactRef,
  SessionSearchResult,
  SessionSearchSnippet,
} from '../../types';
import consoleStyles from '../../styles/console-styles.css?inline';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import '../../components/unified-session-history';

type DateRangePreset = 'last-7' | 'last-30' | 'last-90' | 'all' | 'custom';

/**
 * Keystrokes settle for this long before a search goes out. The query is a
 * server round trip over the whole corpus, so one request per character would
 * be one wasted search per character.
 */
const SEARCH_DEBOUNCE_MS = 400;

/**
 * Snippets shown per matching session. Tunable: a handful of lines is enough
 * to tell a hit from a near miss, and more turns the result list into a
 * transcript nobody asked to read.
 */
const SNIPPETS_PER_SESSION = 3;

/**
 * Sessions per list page. 50 tall cards made the page 30 viewports long on
 * prod (#1585); 20 compact rows fit in about two, and "Load more sessions"
 * pages the rest.
 */
export const SESSION_PAGE_SIZE = 20;

/** Matching sessions requested per search. */
const SEARCH_RESULT_LIMIT = 25;

/**
 * Readable names for the corpus source kinds, so a snippet says why it
 * matched rather than showing the column value.
 */
const MATCH_TAG_LABELS: Record<string, string> = {
  gateway_interaction: 'Model call',
  transcript_message: 'Transcript',
  tool_call: 'Tool call',
  operator_note: 'Operator note',
  session_summary: 'Session summary',
  flow_log: 'Flow log',
  artifact: 'Artifact',
};

/** Readable artifact kinds for an artifact match tag. */
const ARTIFACT_KIND_LABELS: Record<string, string> = {
  transcript: 'Transcript',
  document: 'Document',
  screenshot: 'Screenshot',
  recording: 'Recording',
  screencast: 'Screencast',
  audio: 'Audio',
  generated_file: 'Generated file',
  trace: 'Trace',
};

/**
 * The header lines the indexer writes at the top of an artifact chunk
 * (`backend/preloop/services/session_search_index.py`, `_artifact_header`).
 */
export function artifactHeaderLines(
  artifact: SessionSearchArtifactRef
): string[] {
  const labels = Object.keys(artifact.labels || {})
    .sort()
    .map((key) => {
      const value = artifact.labels[key];
      return `${key}=${Array.isArray(value) ? value.join(' ') : value}`;
    })
    .join(' ');
  return [
    'kind: artifact',
    artifact.kind ? `artifact_kind: ${artifact.kind}` : '',
    artifact.name ? `name: ${artifact.name}` : '',
    artifact.tool_name ? `tool_name: ${artifact.tool_name}` : '',
    labels ? `labels: ${labels}` : '',
  ].filter(Boolean);
}

/** `m:ss` (or `h:mm:ss`) for a transcript cue start in seconds. */
export function formatCueStart(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const h = Math.floor(whole / 3600);
  const m = Math.floor((whole % 3600) / 60);
  const s = String(whole % 60).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`;
}

/**
 * Corpus kinds whose source_id names a turn the transcript can scroll to.
 *
 * Gateway interactions store the api usage id, tool calls and transcript
 * messages store the activity row id, and the transcript keys turns by those
 * same ids. Session summaries, operator notes and flow logs name something
 * else, so a click opens the session rather than a turn.
 */
/**
 * Join marks the server split at a hyphen or other word joiner, so a hit on
 * `alpha-beta` is one highlight rather than two with a gap.
 */
export function joinSplitMarks(text: string): string {
  return text.replace(/<\/mark>([-_./:]+)<mark>/g, '$1');
}

/** Source types offered before any session is loaded. */
const BASE_SOURCE_TYPES: readonly string[] = [
  'flow_execution',
  ...Object.keys(AGENT_KIND_PRESENTATION).filter(
    (kind) => kind !== 'geminicli'
  ),
];

const TURN_JUMP_KINDS = new Set([
  'gateway_interaction',
  'tool_call',
  'transcript_message',
  'operator_note',
]);

@customElement('runtime-sessions-view')
export class RuntimeSessionsView extends LitElement {
  private readonly sessionCosts = new SessionCostAccess(this);
  @state() private costRefused = false;
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private sessions: AccountRuntimeSessionListResponse | null = null;

  /** Runners offered by the "New session" dialog; loaded when it opens. */
  @state()
  private sessionRunners: RunnerRecord[] = [];

  @state()
  private newSessionOpen = false;
  private sessionFromFind?: () => boolean;

  @state()
  private newSessionError = '';

  @state()
  private detail: AccountRuntimeSessionDetailResponse | null = null;

  @state()
  private loading = true;

  @state()
  private detailLoading = false;

  @state()
  private error: string | null = null;

  @state()
  private loadingMore = false;

  @state()
  private moreError: string | null = null;

  @state()
  private selectedSessionId: string | null = null;

  @state() private sort: NonNullable<RuntimeSessionListParams['sort']> =
    'last_activity';
  private nextListOffset = 0;

  @state()
  private interactions: AccountGatewayUsageSearchResponse | null = null;

  @state()
  private activityTimeline: RuntimeSessionActivityItem[] | null = null;

  @state()
  private interactionsLoading = false;

  @state()
  private activityTimelineLoading = false;

  @state()
  private selectedRange: DateRangePreset = 'last-30';

  @state()
  private startDate = '';

  @state()
  private endDate = '';

  @state()
  private searchQuery = '';

  @state() private searchExpanded = new Set<string>();
  @state() private foundSessions: AccountRuntimeSessionListResponse | null =
    null;

  // Content search state. A non empty query puts the page in search mode: the
  // box asks the ranked search endpoint about what agents said and did, not
  // the list endpoint about identifier columns.
  @state()
  private searchResults: SessionSearchResponse | null = null;

  @state()
  private searchLoading = false;

  @state()
  private searchError: string | null = null;

  /**
   * The turn the transcript should open at, as the identifier the corpus
   * publishes for a matching turn. Mirrored into the location so the link is
   * shareable and survives a reload.
   */
  @state()
  private focusTurnId: string | null = null;

  /** Artifact row to land on (`?artifact=<id>`), kept in the location. */
  @state()
  private focusArtifactId: string | null = null;

  @state()
  private sessionSourceType = 'all';

  @state()
  private status = 'all';

  @state()
  private workspaceId = '';

  private seenWorkspaces = new Map<string, string>();

  /** "Has artifacts" list filter: `all`, `any`, or one artifact kind. */
  @state()
  private hasArtifacts = 'all';

  @state()
  private interactionQuery = '';

  @state()
  private gatewaySearchQuery = '';

  @state()
  private actionLoading = false;

  @state()
  private gatewayEvents: FlowGatewayEvent[] = [];

  @state()
  private gatewayEventsLoading = false;

  @state()
  private gatewayEventsError: string | null = null;

  @state()
  private featureFlags: Record<string, boolean | string[]> = {};

  private initialized = false;
  private unsubscribeRealtime?: () => void;
  private refreshTimer: number | null = null;
  private refreshAfterReading = false;
  private focusWhenLoaded = false;
  /** When the list was last requested, for the live refresh interval. */
  private lastListLoadAt = 0;
  @state() private listLoadInFlight = false;
  /** Quiet time after a live event before the list is asked again. */
  static LIVE_REFRESH_DEBOUNCE_MS = 250;
  /** Live events refresh the list at most this often. */
  static LIVE_REFRESH_MIN_INTERVAL_MS = 10_000;
  @state() private filtersOpen = false;
  private searchDebounce: number | null = null;
  private loadSequence = 0;
  private searchController?: AbortController;
  private searchSequence = 0;
  private appliedLocationSearch = '';
  @state() private investigationSession?: RuntimeSessionSummary;
  @state() private spawnId: string | null = null;
  private linkedWorkerSession: string | null = null;
  private appliedQuery = '';
  private previousMatches: Array<Record<string, unknown>> = [];

  private get historyQuery(): string {
    const value = window.history.state?.sessionQuery;
    return typeof value === 'string' ? value : '';
  }
  private onPopState = () => {
    if (
      isNewConsole() &&
      !new URLSearchParams(location.search).has('sessionId')
    )
      return;
    this.applyLocation();
  };

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }

      .page {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      /* The collection bar: the same inline row the Agents and Flows lists
         use, so the filters sit on the page instead of inside a card of
         their own. Slotted content lives in this view's tree, so these
         rules reach the selects and the Apply/Reset pair. They share one
         row with the search at 1440 instead of claiming 180px each and
         wrapping (#1689). */
      .session-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
      }
      @media (max-width: 720px) {
        .session-actions sl-button {
          --sl-input-height-small: 44px;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .session-actions[page-links] sl-button {
          --sl-input-height-small: 44px;
        }
      }
      .search-options[hidden] {
        display: none;
      }
      .search-options {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
        margin-block-start: calc(-1 * var(--sl-spacing-medium));
      }
      .filter-chip {
        display: inline-flex;
        align-items: center;
        max-width: 100%;
        gap: 8px;
        min-height: 32px;
        padding: 4px 10px;
        border-radius: var(--sl-border-radius-pill);
        border: 1px solid var(--sl-color-neutral-300);
        color: var(--sl-color-neutral-800);
        background: var(--sl-color-neutral-50);
        font: inherit;
        font-size: var(--console-text-meta, 13px);
        cursor: pointer;
      }
      .filter-chip span:first-child {
        overflow-wrap: anywhere;
      }
      .filter-chip:hover {
        border-color: var(--console-link-color);
      }
      [data-testid='toggle-filters'] {
        width: 110px;
        flex: none;
      }
      list-toolbar sl-select[hidden] {
        display: none;
      }
      list-toolbar sl-select,
      list-toolbar sl-input[type='date'] {
        min-width: 150px;
        flex: 1 0 150px;
        width: 150px;
      }

      list-toolbar sl-select::part(form-control-label) {
        font-size: var(--console-text-meta);
      }
      .filter-actions {
        min-width: 116px;
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: end;
      }

      .filter-actions[hidden] {
        display: flex;
        visibility: hidden;
      }
      .search-list {
        min-width: 0;
      }
      /* The account browser replaces the split sidebar with a full-width list.
         Its loading preview should occupy the same column. */
      .sessions-page .session-list-preview {
        max-width: none;
      }

      .sessions-page.has-detail .list-chrome,
      .sessions-page.has-detail .search-list {
        display: none;
      }
      .sessions-page.has-detail .page {
        gap: 0;
      }
      .sessions-page.has-detail .dashboard {
        max-width: none;
      }

      .layout {
        display: grid;
        grid-template-columns: minmax(320px, 380px) minmax(0, 1fr);
        gap: var(--sl-spacing-large);
      }

      .session-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .more {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        justify-content: center;
        margin-top: var(--sl-spacing-medium);
      }

      .error {
        color: var(--sl-color-danger-700);
      }

      .titles-upsell-hint {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        width: 100%;
        margin-bottom: var(--sl-spacing-small);
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 1px dashed var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
        background: transparent;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        text-align: left;
        cursor: pointer;
      }

      .embedding-settings-toggle {
        display: block;
        margin: 0 0 0 auto;
        padding: 0;
        border: none;
        background: transparent;
        color: var(--console-link-color);
        min-height: 32px;
        font-size: var(--console-text-meta, 13px);
        cursor: pointer;
      }

      .embedding-settings {
        width: 100%;
        display: block;
        margin-bottom: var(--sl-spacing-medium);
      }

      .titles-upsell-hint:hover {
        border-color: var(--sl-color-primary-400);
        color: var(--sl-color-primary-600);
      }

      .session-item {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
        cursor: pointer;
      }

      .session-item.selected {
        border-color: var(--sl-color-primary-500);
        box-shadow: 0 0 0 1px var(--sl-color-primary-300);
      }

      .session-item-title {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
        overflow-wrap: anywhere;
      }

      .session-item-meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-top: var(--sl-spacing-2x-small);
        overflow-wrap: anywhere;
      }

      .detail-stack {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .summary-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
        gap: var(--sl-spacing-medium);
      }

      .summary-card {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-0);
      }

      .summary-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .summary-value {
        font-size: 1.3rem;
        font-weight: 700;
        color: var(--sl-color-neutral-900);
        margin-top: var(--sl-spacing-2x-small);
      }

      .summary-detail {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-top: var(--sl-spacing-2x-small);
      }

      .breakdown-list,
      .interaction-list {
        display: flex;
        flex-direction: column;
      }

      .breakdown-header,
      .breakdown-row {
        display: grid;
        grid-template-columns: minmax(0, 2fr) 110px 110px 110px;
        gap: var(--sl-spacing-small);
        align-items: center;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .breakdown-header {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        font-weight: 600;
      }

      .breakdown-row:last-child,
      .interaction-row:last-child {
        border-bottom: none;
      }

      .cell-numeric {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }

      .interaction-toolbar {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: end;
        flex-wrap: wrap;
      }

      .interaction-toolbar sl-input {
        min-width: 260px;
      }

      .search-summary {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin: var(--sl-spacing-small) 0;
      }

      .interaction-row {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }

      .interaction-header {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        align-items: flex-start;
      }

      .interaction-title {
        font-weight: 600;
        color: var(--sl-color-neutral-900);
      }

      .interaction-meta,
      .interaction-excerpt,
      .detail-meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .interaction-excerpt {
        color: var(--sl-color-neutral-800);
      }

      .gateway-events-panel {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }

      .gateway-event {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-0);
      }

      .gateway-event::part(summary) {
        padding: var(--sl-spacing-medium);
      }

      .gateway-event::part(content) {
        border-top: 1px solid var(--sl-color-neutral-200);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
      }

      .gateway-event-summary,
      .gateway-event-meta {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
        gap: var(--sl-spacing-small);
      }

      .gateway-event-meta {
        margin-bottom: var(--sl-spacing-medium);
      }

      .gateway-event-label {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-x-small);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        font-weight: 600;
        margin-bottom: var(--sl-spacing-2x-small);
      }

      .gateway-event-value {
        color: var(--sl-color-neutral-900);
        font-size: var(--sl-font-size-small);
        overflow-wrap: anywhere;
      }

      .gateway-badges {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
      }

      .payload-section-title {
        font-size: var(--sl-font-size-small);
        font-weight: 600;
        color: var(--sl-color-neutral-700);
        margin-bottom: var(--sl-spacing-small);
      }

      .payload-block {
        background: var(--sl-color-neutral-100);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-medium);
        max-height: 320px;
        overflow: auto;
      }

      .payload-block pre {
        margin: 0;
        white-space: pre-wrap;
        word-break: break-word;
        font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', 'Consolas', monospace;
        font-size: 12px;
        line-height: 1.5;
      }

      .conversation-preview-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }

      .conversation-preview-message {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-100);
        padding: var(--sl-spacing-medium);
      }

      .conversation-preview-header {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        margin-bottom: var(--sl-spacing-small);
      }

      .conversation-preview-title {
        font-weight: 600;
        color: var(--sl-color-neutral-800);
      }

      .conversation-preview-text {
        margin: 0;
        white-space: pre-wrap;
        word-break: break-word;
        font-family: 'Monaco', 'Menlo', 'Ubuntu Mono', 'Consolas', monospace;
        font-size: 12px;
        line-height: 1.5;
        color: var(--sl-color-neutral-900);
      }

      /* Match the observer's default list width and its single-column
         layout on phones. The bars stay still while the request is pending. */
      .session-list-preview {
        max-width: 360px;
      }

      @media (max-width: 950px) {
        .session-list-preview {
          max-width: none;
        }
      }

      .session-preview-row {
        display: grid;
        gap: 8px;
        padding: 8px var(--sl-spacing-small);
        border-block-end: 1px solid var(--console-hairline);
        border-inline-start: 3px solid transparent;
      }

      .session-preview-row span {
        height: 12px;
        border-radius: var(--sl-border-radius-small);
        background: var(--sl-color-neutral-200);
      }

      .session-preview-title {
        width: 64%;
      }

      .session-preview-row:nth-child(even) .session-preview-title {
        width: 48%;
      }

      .session-preview-source {
        width: 44%;
      }

      .session-preview-metrics {
        width: 30%;
      }

      .session-preview-status {
        margin: var(--sl-spacing-small) 0 0;
        color: var(--console-meta-color);
        font-size: var(--sl-font-size-small);
      }

      .empty-state,
      .loading-state {
        text-align: center;
        padding: var(--sl-spacing-x-large);
        color: var(--sl-color-neutral-600);
      }

      .empty-state sl-icon,
      .loading-state sl-spinner {
        font-size: 2rem;
        margin-bottom: var(--sl-spacing-small);
      }

      /* Content search results: one block per session, a few snippets each. */
      .search-results {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .search-result-header {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-small);
      }

      .search-result-meta {
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
      }

      .snippet-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-x-small);
      }

      .snippet {
        display: block;
        width: 100%;
        text-align: left;
        border: 0;
        border-top: 1px solid var(--console-hairline);
        border-radius: 0;
        background: transparent;
        padding: var(--sl-spacing-small) 0;
        cursor: pointer;
        font: inherit;
        color: inherit;
      }

      .snippet:hover,
      .snippet:focus-visible {
        background: var(--console-hover-tint);
      }

      .snippet-header {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        align-items: center;
        margin-bottom: var(--sl-spacing-2x-small);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .snippet-text {
        white-space: pre-wrap;
        word-break: break-word;
        font-size: var(--sl-font-size-small);
        line-height: 1.5;
      }

      .snippet-text mark {
        background: var(--sl-color-warning-200);
        color: inherit;
      }

      .snippet-text.muted {
        color: var(--console-meta-color);
        font-style: italic;
      }

      .snippet-open-hint {
        margin-top: var(--sl-spacing-2x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }

      .search-meta {
        margin: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }

      a.snippet {
        box-sizing: border-box;
        text-decoration: none;
      }

      .search-notices {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      @media (max-width: 1100px) {
        .layout {
          grid-template-columns: 1fr;
        }
      }

      @media (max-width: 720px) {
        list-toolbar sl-select {
          --sl-input-height-small: 44px;
        }
        /* Phone: 44px tap target (DESIGN.md D24). */
        sl-button.new-runner-session {
          --sl-input-height-small: 44px;
        }

        .filter-actions {
          margin-left: 0;
          width: 100%;
        }

        .breakdown-header {
          display: none;
        }

        .breakdown-row {
          grid-template-columns: 1fr;
        }

        .cell-numeric {
          text-align: left;
        }
      }
    `,
  ];

  private readonly route = new SessionsRoute(
    this,
    () => this.startReader(),
    () => this.stopReader()
  );

  private startReader(): void {
    if (!this.initialized) {
      if (this.selectedRange !== 'custom') {
        this.applyPresetDates(this.selectedRange);
      }
      this.initialized = true;
      // Read the location before the first load: a shared link carries the
      // query and the turn it was found in, not only the session.
      this.readLocation();
      const needsOptimizationFlag =
        new URLSearchParams(location.search).get('replay') === 'optimize';
      void this.loadFeatureFlags();
      // A direct link only needs the observer's authorized detail lookup.
      // Defer the collection until Back, even for an off-page session.
      if (this.selectedSessionId && !this.isSearching)
        this.loading = needsOptimizationFlag;
      else void this.loadSessions();
      if (this.isSearching) {
        void this.loadSearchResults();
      }
      this.connectRealtime();
      window.addEventListener('popstate', this.onPopState);
      window.addEventListener('keydown', this.handleSearchShortcut);
    }
  }

  private stopReader(): void {
    this.initialized = false;
    document.removeEventListener('visibilitychange', this.resumeRefresh);
    this.loadSequence++;
    this.unsubscribeRealtime?.();
    if (this.refreshTimer !== null) {
      window.clearTimeout(this.refreshTimer);
      this.refreshTimer = null;
    }
    this.cancelSearchDebounce();
    this.searchSequence++;
    this.searchController?.abort();
    window.removeEventListener('popstate', this.onPopState);
    window.removeEventListener('keydown', this.handleSearchShortcut);
  }

  /** Reused routes do not reconnect or emit popstate on in-page links. */
  onAfterEnter(): void {
    if (this.route.enter()) this.applyLocation();
  }

  /** Whether the page is answering a content query rather than listing. */
  private get isSearching(): boolean {
    return this.searchQuery.trim() !== '';
  }

  /** Pull the deep linkable state out of the current location. */
  private readLocation(): void {
    this.appliedLocationSearch = window.location.search;
    const params = new URLSearchParams(window.location.search);
    this.selectedSessionId = params.get('sessionId');
    this.spawnId = params.get('spawn_id');
    this.linkedWorkerSession = this.selectedSessionId;
    this.searchQuery =
      params.get('q') ??
      takeSessionSearch(params.get('searchRef')) ??
      this.historyQuery;
    this.appliedQuery = this.searchQuery;
    this.focusTurnId = params.get('turn');
    this.focusArtifactId = params.get('artifact');
    const range = params.get('range');
    this.selectedRange = [
      'last-7',
      'last-30',
      'last-90',
      'all',
      'custom',
    ].includes(range ?? '')
      ? (range as DateRangePreset)
      : 'last-30';
    if (this.selectedRange === 'custom') {
      this.startDate = validFilterDate(params.get('from'));
      this.endDate = validFilterDate(params.get('to'));
    } else {
      this.applyPresetDates(this.selectedRange);
    }
    this.sessionSourceType = params.get('source_type') ?? 'all';
    this.status = params.get('status') ?? 'all';
    this.workspaceId = params.get('workspace_id') ?? '';
    this.hasArtifacts = params.get('has_artifacts') ?? 'all';
    const sort = params.get('sort');
    this.sort = ['started', 'cost', 'requests'].includes(sort ?? '')
      ? (sort as typeof this.sort)
      : 'last_activity';
    if (params.has('q') || params.has('searchRef')) this.syncUrl();
  }

  /**
   * Restore the view for a routed link or browser history navigation.
   *
   * A snippet click pushes a location, so going back has to put the page in
   * the state that location names rather than leaving a url that no longer
   * matches what is on screen.
   */
  private applyLocation(): void {
    // Back/Forward can reach both the router hook and the popstate listener.
    if (
      window.location.search === this.appliedLocationSearch &&
      this.historyQuery === this.appliedQuery
    )
      return;
    this.previousMatches = [];
    const previousQuery = this.searchQuery;
    const previousFilters = JSON.stringify(this.buildListParams());
    const wasReading = !!this.selectedSessionId;
    this.readLocation();
    const changedFilters =
      previousFilters !== JSON.stringify(this.buildListParams());
    this.cancelSearchDebounce();
    const returning = wasReading && !this.selectedSessionId;
    if (!this.isSearching) {
      this.clearSearchResults();
      if (
        changedFilters ||
        (!this.selectedSessionId && !this.sessions && !this.listLoadInFlight)
      )
        void this.loadSessions(this.sessions !== null);
      if (returning) this.resumeList(true);
      return;
    }
    if (returning) this.resumeList(true);
    if (
      changedFilters ||
      this.searchQuery !== previousQuery ||
      !this.foundSessions
    ) {
      void this.loadSearchResults();
    }
  }

  private connectRealtime(): void {
    const scheduleRefresh = () => this.scheduleRefresh();
    const unsubscribers = [
      unifiedWebSocketManager.subscribe('runtime_sessions', scheduleRefresh),
      unifiedWebSocketManager.subscribe('managed_agents', scheduleRefresh),
      unifiedWebSocketManager.subscribe('gateway_activity', (message: any) =>
        this.handleGatewayActivity(message)
      ),
      unifiedWebSocketManager.subscribe('audit', scheduleRefresh),
    ];
    this.unsubscribeRealtime = () => {
      for (const unsubscribe of unsubscribers) {
        unsubscribe();
      }
    };
    void unifiedWebSocketManager.connect();
  }

  private handleGatewayActivity(message: any): void {
    const payload = this.gatewayPayload(message?.payload ?? {});
    const sessionId = payload.runtime_session_id;
    const timestamp =
      typeof payload.timestamp === 'string'
        ? payload.timestamp
        : new Date().toISOString();

    if (sessionId === this.selectedSessionId) {
      // Create an optimistic event
      const newEvent = {
        id: message.id || randomUuid(),
        execution_id: message.execution_id || '',
        timestamp,
        type: message.type,
        payload: {
          ...payload,
          outcome:
            message.type === 'model_gateway_request_started'
              ? 'pending'
              : (payload.status_code ?? 0) >= 400
                ? 'error'
                : 'success',
        },
      };

      if (
        this.gatewayEvents &&
        (message.type === 'model_gateway_call' ||
          message.type === 'model_gateway_request_started' ||
          message.type === 'tool_call')
      ) {
        let nextEvents = this.gatewayEvents as any[];
        // Filter out started if completed arrived
        if (message.type !== 'model_gateway_request_started') {
          nextEvents = nextEvents.filter(
            (e) =>
              !(
                e.type === 'model_gateway_request_started' &&
                Math.abs(
                  parseUTCDate(
                    e.timestamp || new Date().toISOString()
                  ).getTime() - parseUTCDate(timestamp).getTime()
                ) < 60000
              )
          );
        }
        this.gatewayEvents = [newEvent, ...nextEvents];
      }

      // Update interactions list if visible
      if (message.type === 'model_gateway_call' && this.interactions) {
        const newInteraction = {
          id: message.id || randomUuid(),
          request: payload.request || {},
          response: payload.response || {},
          error_detail: payload.error_detail,
          timestamp,
          requested_model: payload.requested_model,
          model_alias: payload.model_alias,
          provider_name: payload.provider_name,
          status_code: payload.status_code,
          estimated_cost: payload.estimated_cost,
          total_tokens: payload.total_tokens,
          prompt_tokens: payload.prompt_tokens,
          completion_tokens: payload.completion_tokens,
        } as unknown as GatewayUsageSearchResultItem;
        this.interactions = {
          ...this.interactions,
          items: [newInteraction, ...this.interactions.items],
        };
      }
    }

    // Call scheduleRefresh anyway for non-selected items logic
    this.scheduleRefresh();
  }

  private resumeRefresh = (): void => {
    if (document.hidden) return;
    document.removeEventListener('visibilitychange', this.resumeRefresh);
    this.scheduleRefresh();
  };

  private scheduleRefresh(): void {
    // Live traffic refreshes the list, not a search: re-running a ranked query
    // on every gateway event would reshuffle results under the reader.
    if (this.isSearching) return;
    if (this.selectedSessionId) {
      this.refreshAfterReading = true;
      return;
    }
    if (document.hidden) {
      document.addEventListener('visibilitychange', this.resumeRefresh);
      return;
    }
    // One pending refresh absorbs every event until it fires. On a busy
    // account gateway and audit events arrive many times a second; a debounce
    // that restarts on each one re-fetched the list back to back (#1584).
    if (this.refreshTimer !== null) {
      return;
    }
    const sinceLastLoad = Date.now() - this.lastListLoadAt;
    const delay = Math.max(
      RuntimeSessionsView.LIVE_REFRESH_DEBOUNCE_MS,
      RuntimeSessionsView.LIVE_REFRESH_MIN_INTERVAL_MS - sinceLastLoad
    );
    this.refreshTimer = window.setTimeout(() => {
      this.refreshTimer = null;
      if (this.isSearching) return;
      if (this.selectedSessionId) {
        this.refreshAfterReading = true;
        return;
      }
      if (document.hidden || this.listLoadInFlight) {
        // The list is already on its way; ask again once it lands.
        this.scheduleRefresh();
        return;
      }
      void this.loadSessions(true);
    }, delay);
  }

  private getLocalDateString(date: Date): string {
    const year = date.getFullYear();
    const month = `${date.getMonth() + 1}`.padStart(2, '0');
    const day = `${date.getDate()}`.padStart(2, '0');
    return `${year}-${month}-${day}`;
  }

  private applyPresetDates(range: Exclude<DateRangePreset, 'custom'>) {
    if (range === 'all') {
      this.startDate = '';
      this.endDate = '';
      return;
    }

    const today = new Date();
    const startDate = new Date(today);
    const days = range === 'last-7' ? 7 : range === 'last-30' ? 30 : 90;
    startDate.setDate(startDate.getDate() - (days - 1));
    this.startDate = this.getLocalDateString(startDate);
    this.endDate = this.getLocalDateString(today);
  }

  /** Start of the requested range as an instant, or null when unbounded. */
  private rangeStartIso(): string | null {
    return this.startDate
      ? new Date(`${this.startDate}T00:00:00`).toISOString()
      : null;
  }

  /** End of the requested range as an instant, or null when unbounded. */
  private rangeEndIso(): string | null {
    return this.endDate
      ? new Date(`${this.endDate}T23:59:59.999`).toISOString()
      : null;
  }

  private buildListParams(): RuntimeSessionListParams {
    const params: RuntimeSessionListParams = {
      workspaceId: this.workspaceId || undefined,
      limit: SESSION_PAGE_SIZE,
      includeRelated: true,
      status: this.status as 'all' | 'active' | 'ended',
      sort: this.sort,
    };

    const startDate = this.rangeStartIso();
    const endDate = this.rangeEndIso();
    if (startDate) {
      params.startDate = startDate;
    }
    if (endDate) {
      params.endDate = endDate;
    }
    // A product option is an agent kind, not a source type: a live Cursor
    // or Copilot CLI session is recorded as `desktop_agent` with that kind,
    // so the kind filter is the one that finds it.
    if (this.sessionSourceType !== 'all') {
      if (
        Object.prototype.hasOwnProperty.call(
          AGENT_KIND_PRESENTATION,
          this.sessionSourceType
        )
      ) {
        params.agentKind = this.sessionSourceType;
      } else {
        params.sessionSourceType = this.sessionSourceType;
      }
    }
    if (this.hasArtifacts !== 'all') {
      params.hasArtifacts = this.hasArtifacts;
    }

    return params;
  }

  /**
   * Merge identity matches with ranked content for the current query.
   *
   * Sequenced like the list load: a slow earlier search must never overwrite
   * the answer to what the operator is typing now.
   */
  private async loadSearchResults(): Promise<void> {
    const query = this.searchQuery.trim();
    if (!query) {
      this.clearSearchResults();
      return;
    }

    const seq = ++this.searchSequence;
    this.searchController?.abort();
    this.searchController = new AbortController();
    this.searchLoading = true;
    this.searchError = null;
    try {
      const results = await findRuntimeSessions(
        {
          ...this.buildListParams(),
          query,
          limit: SEARCH_RESULT_LIMIT,
        },
        this.searchController.signal
      );
      if (seq !== this.searchSequence) return;
      if (!Array.isArray(results.items))
        throw new Error('Invalid session list');
      this.previousMatches = [];
      this.foundSessions = results;
      if (
        results.items.some(sessionCostWithheld) ||
        results.related_sessions?.some(sessionCostWithheld)
      ) {
        this.costRefused = true;
      }
      this.searchResults = results.content_search ?? null;
      if (results.search_warning && !results.items.length)
        this.searchError = results.search_warning;
    } catch (error) {
      if (seq !== this.searchSequence) return;
      this.costRefused = true;
      console.error('Failed to search session content:', error);
      this.searchResults = null;
      this.foundSessions = null;
      this.searchError =
        error instanceof Error
          ? error.message
          : 'Failed to search session content';
    } finally {
      if (seq === this.searchSequence) {
        this.searchLoading = false;
      }
    }
  }

  private clearSearchResults(): void {
    // A newer sequence number also abandons any search still in flight.
    this.searchSequence += 1;
    this.searchController?.abort();
    this.searchResults = null;
    this.foundSessions = null;
    this.searchError = null;
    this.searchLoading = false;
    this.previousMatches = [];
    this.focusTurnId = null;
  }

  private buildDetailParams(): RuntimeSessionDetailParams {
    return {};
  }

  private buildInteractionsParams(): RuntimeSessionInteractionsParams {
    const params: RuntimeSessionInteractionsParams = {
      interactionLimit: 50,
    };

    if (this.interactionQuery.trim()) {
      params.interactionQuery = this.interactionQuery.trim();
    }

    return params;
  }

  private async loadFeatureFlags() {
    try {
      const features = await getFeatures();
      this.featureFlags = features.features || {};
    } catch {
      this.featureFlags = {};
    } finally {
      // Only a direct optimize link waits for its capability check. Otherwise
      // the observer would discard the requested mode as unavailable.
      if (this.selectedSessionId && !this.isSearching && !this.listLoadInFlight)
        this.loading = false;
    }
    try {
      // Passive premium hint only (title upsell); 402s remain the real gate.
      this.isPremium = (await getEntitlements()).premium;
    } catch {
      this.isPremium = true;
    }
  }

  @state() private isPremium = true;
  /**
   * Whether the semantic search opt in card is open. Closed by default, and
   * the card reads its setting only once opened, so a page load does not pay
   * for the corpus progress count nobody asked to see.
   */
  @state() private embeddingSettingsOpen = false;

  /** Open the shell upgrade modal for AI session titles (passive list hint). */
  private openTitlesUpgrade(): void {
    window.dispatchEvent(
      new CustomEvent('show-upgrade-modal', {
        detail: { feature: 'session_titles', code: 'upgrade_required' },
        bubbles: true,
        composed: true,
      })
    );
  }

  private async loadSessions(isSoftRefresh = false) {
    document.removeEventListener('visibilitychange', this.resumeRefresh);
    const started = performance.now();
    const seq = ++this.loadSequence;
    this.refreshAfterReading = false;
    this.lastListLoadAt = Date.now();
    this.listLoadInFlight = true;
    if (!isSoftRefresh) {
      this.loading = true;
      this.error = null;
    }

    try {
      const result = await getAccountRuntimeSessions(this.buildListParams());
      if (seq !== this.loadSequence) return;
      if (!Array.isArray(result.items)) throw new Error('Invalid session list');
      this.sessions = result;
      // Replacing the list does not replace an older search or off-page pin.
      this.costRefused =
        result.items.some(sessionCostWithheld) ||
        !!result.related_sessions?.some(sessionCostWithheld);
      if (this.investigationSession && this.costRefused) {
        this.investigationSession = {
          ...this.investigationSession,
          ...WITHHELD_SESSION_COST,
        };
      }
      this.nextListOffset = result.items.length;
      this.moreError = null;
    } catch (error) {
      if (seq !== this.loadSequence) return;
      this.costRefused = true;
      console.error('Failed to load sessions:', error);
      if (!isSoftRefresh) {
        this.error =
          error instanceof Error ? error.message : 'Failed to load sessions';
        this.sessions = null;
        this.detail = null;
      }
    } finally {
      if (seq === this.loadSequence) {
        this.loading = false;
        this.listLoadInFlight = false;
        if (this.focusWhenLoaded) {
          this.focusWhenLoaded = false;
          if (!this.selectedSessionId && !this.isSearching && this.isConnected)
            void this.restoreListFocus();
        }
        if (!isSoftRefresh && this.sessions?.items.length && !this.isSearching)
          void this.measureListReady(seq, started);
      }
    }
  }

  private observerSessions(): RuntimeSessionSummary[] {
    const rows = new Map<string, RuntimeSessionSummary>();
    for (const row of [
      ...(this.sessions?.items ?? []),
      ...(this.sessions?.related_sessions ?? []),
      ...(this.detail?.related_sessions ?? []),
    ]) {
      if (!rows.has(row.id) || row.cost_withheld) rows.set(row.id, row);
    }
    return [...rows.values()];
  }

  /**
   * Append the next page of the list to the rows already on screen.
   *
   * Offset, not cursor: the backend contract pages the session list by offset
   * and returns the authoritative `total`, so "load more" just asks for the
   * rows starting at the current count. Sequenced against `loadSequence` so a
   * filter change or live refresh that replaces the list abandons the older
   * page instead of splicing it onto a list it no longer belongs to.
   */
  private async loadMoreSessions(): Promise<void> {
    const current = this.sessions;
    if (!current || this.loadingMore || this.listLoadInFlight) return;
    const seq = this.loadSequence;
    this.loadingMore = true;
    this.moreError = null;
    try {
      const page = await getAccountRuntimeSessions({
        ...this.buildListParams(),
        offset: this.nextListOffset,
      });
      if (seq !== this.loadSequence) return;
      this.nextListOffset += page.items.length;
      // A mutable sort key can move a row between offset pages.
      // Drop those; a live refresh replaces the window if the order moved.
      const seen = new Set(current.items.map((item) => item.id));
      if (
        page.items.some(sessionCostWithheld) ||
        page.related_sessions?.some(sessionCostWithheld)
      )
        this.costRefused = true;
      this.sessions = {
        ...page,
        items: [
          ...current.items,
          ...(page.items ?? []).filter((item) => !seen.has(item.id)),
        ],
      };
    } catch (error) {
      if (seq !== this.loadSequence) return;
      this.moreError =
        error instanceof Error
          ? error.message
          : 'Could not load more sessions.';
    } finally {
      // Always clear: this flag tracks THIS request, and only one load-more
      // can be in flight at a time. A superseding load (live refresh or
      // filter change) bumps loadSequence and would otherwise leave the
      // button stuck in its loading state forever.
      this.loadingMore = false;
    }
  }

  private async loadDetail(isSoftRefresh = false) {
    if (!this.selectedSessionId) {
      this.detail = null;
      this.interactions = null;
      this.activityTimeline = null;
      this.gatewayEvents = [];
      this.gatewayEventsError = null;
      return;
    }

    if (!isSoftRefresh) {
      this.detailLoading = true;
    }
    try {
      const detail = await getAccountRuntimeSessionDetail(
        this.selectedSessionId,
        this.buildDetailParams()
      );
      if (detail.session.id !== this.selectedSessionId) return;
      this.detail = detail;
      if (sessionCostWithheld(detail.session)) this.costRefused = true;
      // Disabled in favor of unified-session-history
      // this.loadInteractions(isSoftRefresh);
      // this.loadActivityTimeline(isSoftRefresh);
      // await this.loadGatewayEvents(
      //   this.detail.session.flow_execution_id,
      //   isSoftRefresh
      // );
    } catch (error) {
      console.error('Failed to load session detail:', error);
      if (!isSoftRefresh) {
        this.error =
          error instanceof Error
            ? error.message
            : 'Failed to load session detail';
        this.detail = null;
        this.gatewayEvents = [];
        this.gatewayEventsError = null;
      }
    } finally {
      if (!isSoftRefresh) {
        this.detailLoading = false;
      }
    }
  }

  private async loadInteractions(isSoftRefresh = false) {
    if (!this.selectedSessionId) return;
    if (!isSoftRefresh) this.interactionsLoading = true;
    try {
      this.interactions = await getAccountRuntimeSessionInteractions(
        this.selectedSessionId,
        this.buildInteractionsParams()
      );
    } catch (error) {
      console.error('Failed to load interactions:', error);
    } finally {
      if (!isSoftRefresh) this.interactionsLoading = false;
    }
  }

  private async loadActivityTimeline(isSoftRefresh = false) {
    if (!this.selectedSessionId) return;
    if (!isSoftRefresh) this.activityTimelineLoading = true;
    try {
      const resp = await getAccountRuntimeSessionActivityTimeline(
        this.selectedSessionId
      );
      this.activityTimeline = resp.items;
    } catch (error) {
      console.error('Failed to load activity timeline:', error);
    } finally {
      if (!isSoftRefresh) this.activityTimelineLoading = false;
    }
  }

  private async loadGatewayEvents(
    flowExecutionId: string | null | undefined,
    isSoftRefresh = false
  ): Promise<void> {
    if (!flowExecutionId && !this.selectedSessionId) {
      this.gatewayEvents = [];
      this.gatewayEventsError = null;
      if (!isSoftRefresh) this.gatewayEventsLoading = false;
      return;
    }

    if (!isSoftRefresh) this.gatewayEventsLoading = true;
    this.gatewayEventsError = null;
    try {
      let result;
      if (flowExecutionId) {
        result = await getFlowExecutionGatewayEvents(flowExecutionId);
      } else {
        result = await getRuntimeSessionGatewayEvents(this.selectedSessionId!);
      }
      this.gatewayEvents = (result.logs || []).filter(
        (event) => event?.type === 'model_gateway_call'
      );
    } catch (error) {
      console.error('Failed to load gateway events:', error);
      if (!isSoftRefresh) {
        this.gatewayEvents = [];
        this.gatewayEventsError =
          error instanceof Error
            ? error.message
            : 'Failed to load gateway events';
      }
    } finally {
      if (!isSoftRefresh) this.gatewayEventsLoading = false;
    }
  }

  /**
   * Keep session and turn links portable. Search text stays with this history entry
   * unless the reader explicitly copies a link including the query.
   */
  private syncUrl(options: { push?: boolean } = {}) {
    const url = new URL(window.location.href);
    if (url.searchParams.get('sessionId') !== this.selectedSessionId) {
      this.spawnId = null;
      url.searchParams.delete('spawn_id');
    }
    if (this.selectedSessionId) {
      url.searchParams.set('sessionId', this.selectedSessionId);
    } else {
      url.searchParams.delete('sessionId');
      url.searchParams.delete('replay');
    }
    const query = this.searchQuery.trim();
    url.searchParams.delete('q');
    url.searchParams.delete('searchRef');
    if (this.focusTurnId) {
      url.searchParams.set('turn', this.focusTurnId);
    } else {
      url.searchParams.delete('turn');
    }
    if (this.focusArtifactId) {
      url.searchParams.set('artifact', this.focusArtifactId);
    } else {
      url.searchParams.delete('artifact');
    }
    const filters = {
      sort: this.sort === 'last_activity' ? '' : this.sort,
      range: this.selectedRange === 'last-30' ? '' : this.selectedRange,
      source_type:
        this.sessionSourceType === 'all' ? '' : this.sessionSourceType,
      status: this.status === 'all' ? '' : this.status,
      workspace_id: this.workspaceId,
      has_artifacts: this.hasArtifacts === 'all' ? '' : this.hasArtifacts,
      from: this.selectedRange === 'custom' ? this.startDate : '',
      to: this.selectedRange === 'custom' ? this.endDate : '',
    };
    for (const [key, value] of Object.entries(filters)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    const target = consoleHref(`${url.pathname}${url.search}${url.hash}`);
    if (options.push) {
      window.history.pushState(
        { ...historyStateForNavigation('push'), sessionQuery: query },
        '',
        target
      );
    } else {
      window.history.replaceState(
        { ...window.history.state, sessionQuery: query },
        '',
        target
      );
    }
    this.appliedLocationSearch = url.search;
    this.appliedQuery = query;
  }

  private handleRangeChange(event: Event) {
    const value = (event.target as HTMLInputElement & { value: string })
      .value as DateRangePreset;
    this.selectedRange = value;
    if (value !== 'custom') {
      this.applyPresetDates(value);
    }
    void this.applyFilters();
  }

  private handleStartDateChange(event: Event) {
    this.startDate = (
      event.target as HTMLInputElement & { value: string }
    ).value;
    this.selectedRange = 'custom';
    void this.applyFilters();
  }

  private handleEndDateChange(event: Event) {
    this.endDate = (event.target as HTMLInputElement & { value: string }).value;
    this.selectedRange = 'custom';
    void this.applyFilters();
  }

  /**
   * The bar searches session content as you type.
   *
   * A query asks what the agents said and did, so it goes to the ranked
   * content search rather than the list filter over identifier columns. An
   * empty box is still browsing, so it returns to the plain list. Either way
   * the keystrokes are debounced: one request when typing stops, not one per
   * character.
   */
  private handleSearchChange(event: CustomEvent<{ value: string }>) {
    if (
      this.searchDebounce === null &&
      !this.searchLoading &&
      !this.searchError
    ) {
      this.previousMatches = this.searchResultSessions();
    }
    ++this.searchSequence;
    this.searchController?.abort();
    this.searchQuery = event.detail.value;
    this.searchLoading = false;
    this.searchResults = null;
    this.foundSessions = null;
    this.searchError = null;
    this.cancelSearchDebounce();
    this.searchDebounce = window.setTimeout(() => {
      this.searchDebounce = null;
      void this.runQuery();
    }, SEARCH_DEBOUNCE_MS);
  }

  /** Search when there is a query, list when there is not. */
  private async runQuery(): Promise<void> {
    if (this.isSearching) {
      this.syncUrl();
      await this.loadSearchResults();
      return;
    }
    this.clearSearchResults();
    this.syncUrl();
    await this.loadSessions(this.sessions !== null);
  }

  private cancelSearchDebounce(): void {
    if (this.searchDebounce !== null) {
      window.clearTimeout(this.searchDebounce);
      this.searchDebounce = null;
    }
  }

  private handleSessionSourceTypeChange(event: Event) {
    const value = (event.target as HTMLInputElement & { value: string }).value;
    // The select re-reports its value when its options change; that is not
    // the operator choosing a filter, and reloading on it loops.
    if (!value || value === this.sessionSourceType) {
      return;
    }
    this.sessionSourceType = value;
    void this.applyFilters();
  }

  private handleStatusChange(event: Event) {
    this.status = (event.target as HTMLInputElement & { value: string }).value;
    void this.applyFilters();
  }

  private handleHasArtifactsChange(event: Event) {
    this.hasArtifacts = (
      event.target as HTMLInputElement & { value: string }
    ).value;
    void this.applyFilters();
  }

  private handleInteractionQueryChange(event: Event) {
    this.interactionQuery = (
      event.target as HTMLInputElement & { value: string }
    ).value;
  }

  private handleInteractionQueryKeydown(event: KeyboardEvent) {
    if (event.key !== 'Enter') {
      return;
    }
    event.preventDefault();
    void this.applyInteractionSearch();
  }

  private handleGatewaySearchQueryChange(event: Event) {
    this.gatewaySearchQuery = (
      event.target as HTMLInputElement & { value: string }
    ).value;
  }

  private async applyFilters() {
    this.previousMatches = [];
    this.cancelSearchDebounce();
    await this.runQuery();
    if (this.isSearching) {
      // The filters bound the list as well, so it stays in step for the
      // moment the query is cleared.
      await this.loadSessions(this.sessions !== null);
    }
  }

  private async clearFilters() {
    this.cancelSearchDebounce();
    this.selectedRange = 'last-30';
    this.applyPresetDates('last-30');
    this.searchQuery = '';
    this.sessionSourceType = 'all';
    this.status = 'all';
    this.workspaceId = '';
    this.hasArtifacts = 'all';
    this.sort = 'last_activity';
    this.interactionQuery = '';
    this.clearSearchResults();
    this.syncUrl();
    await this.loadSessions(this.sessions !== null);
  }

  private applyInteractionSearch() {
    this.interactions = null;
    this.loadInteractions();
  }

  private gatewayPayload(
    payload: FlowGatewayEvent['payload']
  ): FlowGatewayEvent['payload'] {
    if (
      this.costRefused ||
      !this.sessionCosts.allowed ||
      sessionCostWithheld(this.detail?.session) ||
      (this.investigationSession?.id === this.selectedSessionId &&
        sessionCostWithheld(this.investigationSession)) ||
      sessionCostWithheld(payload) ||
      this.observerSessions().some(
        (row) => row.id === this.selectedSessionId && row.cost_withheld
      )
    ) {
      return { ...withoutCostMetadata(payload), cost_withheld: true };
    }
    return payload;
  }

  private getGatewaySearchText(event: FlowGatewayEvent): string {
    const payload = this.gatewayPayload(event.payload || {});
    const previewText = this.getGatewayPreviewMessages(payload)
      .map(
        (message) =>
          `${message.source || ''} ${message.role || ''} ${message.text || ''}`
      )
      .join('\n');

    return [
      event.type,
      event.timestamp || '',
      payload.endpoint || '',
      payload.endpoint_kind || '',
      payload.model_alias || '',
      payload.requested_model || '',
      payload.provider_name || '',
      payload.gateway_provider || '',
      payload.error_detail || '',
      payload.message || '',
      previewText,
      this.formatGatewayPayload(payload),
    ]
      .filter(Boolean)
      .join('\n')
      .toLowerCase();
  }

  private getFilteredGatewayEvents(): FlowGatewayEvent[] {
    const query = this.gatewaySearchQuery.trim().toLowerCase();
    if (!query) {
      return this.gatewayEvents;
    }
    return this.gatewayEvents.filter((event) =>
      this.getGatewaySearchText(event).includes(query)
    );
  }

  /** Open the "New session" dialog over the runners the account can see. */
  async openNewSession(current?: () => boolean): Promise<void> {
    this.newSessionError = '';
    try {
      const runners = await getRunners('sessions');
      if (current && !current()) return;
      this.sessionRunners = runners.filter((runner) => !runner.ephemeral);
    } catch (error) {
      if (current && !current()) return;
      this.newSessionError =
        error instanceof Error ? error.message : String(error);
      return;
    }
    if (this.sessionRunners.length === 0) {
      this.newSessionError =
        'No runner is registered. Install one on your machine first: preloop runner enable.';
      return;
    }
    this.sessionFromFind = current;
    this.newSessionOpen = true;
  }

  private async closeNewSession(): Promise<void> {
    const fromFind = this.sessionFromFind;
    this.sessionFromFind = undefined;
    this.newSessionOpen = false;
    // Find has closed. Return to the equivalent control on this page.
    await this.updateComplete;
    if (fromFind?.() && !this.selectedSessionId)
      this.renderRoot
        .querySelector<HTMLElement>('.new-runner-session')
        ?.focus();
  }

  private handleRunnerSessionStarted(
    event: CustomEvent<RunnerSessionStarted>
  ): void {
    this.newSessionOpen = false;
    this.selectSession(event.detail.session_id);
    void this.loadSessions(true);
  }

  /** Keep typing shortcuts out of editable fields and open controls. */
  private handleSearchShortcut = (event: KeyboardEvent): void => {
    if (
      event.key !== '/' ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.defaultPrevented
    )
      return;
    if (
      event
        .composedPath()
        .some(
          (node) =>
            node instanceof HTMLElement &&
            (node.isContentEditable ||
              node.matches(
                'input, textarea, select, sl-input, sl-select, sl-dialog[open], [role="textbox"], [role="combobox"]'
              ))
        )
    )
      return;
    event.preventDefault();
    if (this.selectedSessionId) this.backToList(false);
    void this.updateComplete.then(() => {
      const toolbar = this.renderRoot.querySelector('list-toolbar');
      (
        toolbar?.shadowRoot?.querySelector('sl-input') as HTMLElement | null
      )?.focus();
    });
  };

  /** Focus the selected session after a local or global search. */
  public async focusSelectedDetail(): Promise<void> {
    await this.updateComplete;
    const observer = this.renderRoot.querySelector(
      'preloop-session-observer'
    ) as (HTMLElement & { focusDetail(): Promise<void> }) | null;
    await observer?.focusDetail();
  }

  private async measureListReady(seq: number, started: number) {
    await this.updateComplete;
    const observer = this.renderRoot.querySelector<LitElement>(
      'preloop-session-observer'
    );
    await observer?.updateComplete;
    const panel =
      observer?.shadowRoot?.querySelector<LitElement>('session-list-panel');
    await panel?.updateComplete;
    if (
      seq === this.loadSequence &&
      panel?.isConnected &&
      panel.shadowRoot?.querySelector('.session-select')?.getClientRects()
        .length
    )
      measureSession('first-row', started, { scope: 'account' });
  }

  private listScroll?: () => void;

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (
      changed.has('selectedSessionId') &&
      !changed.get('selectedSessionId') &&
      this.selectedSessionId
    ) {
      // The shell scrolls independently of the observer's list on desktop.
      const positions: [Element, number][] = [];
      let node: Element | null = this;
      while (node) {
        if (node.scrollTop) positions.push([node, node.scrollTop]);
        node =
          node.parentElement ?? (node.getRootNode() as ShadowRoot).host ?? null;
      }
      const sidebar = this.renderRoot
        .querySelector('preloop-session-observer')
        ?.shadowRoot?.querySelector('.sidebar');
      if (sidebar) positions.push([sidebar, sidebar.scrollTop]);
      this.listScroll = () => {
        for (const [element, top] of positions) element.scrollTop = top;
      };
    }
  }

  private resultOrigin: HTMLElement | null = null;

  private backToList(restoreFocus = true): void {
    if (isNewConsole()) {
      Router.go('/console/sessions');
      return;
    }
    this.selectedSessionId = null;
    this.focusTurnId = null;
    this.focusArtifactId = null;
    this.syncUrl({ push: true });
    if (!this.sessions && !this.isSearching && !this.listLoadInFlight)
      void this.loadSessions();
    this.resumeList(restoreFocus);
  }

  private resumeList(restoreFocus: boolean): void {
    if (this.refreshAfterReading && !this.isSearching) {
      this.refreshAfterReading = false;
      this.scheduleRefresh();
    }
    // A cold Back has no observer until the first page finishes loading.
    // Slash deliberately sends focus to search instead.
    this.focusWhenLoaded = restoreFocus && this.loading && !this.isSearching;
    if (restoreFocus && !this.focusWhenLoaded) void this.restoreListFocus();
  }

  private restoreListFocus(): Promise<void> {
    const started = performance.now();
    return this.updateComplete.then(async () => {
      const observer = this.renderRoot.querySelector(
        'preloop-session-observer'
      );
      await (observer as LitElement | null)?.updateComplete;
      if (this.selectedSessionId) return;
      const panel = observer?.shadowRoot?.querySelector('session-list-panel');
      await (panel as LitElement | null)?.updateComplete;
      if (this.selectedSessionId || !this.isConnected) return;
      const target = this.isSearching
        ? this.resultOrigin?.isConnected
          ? this.resultOrigin
          : this.renderRoot.querySelector<HTMLElement>(
              '.snippet, .session-item-title a'
            )
        : panel?.shadowRoot?.querySelector<HTMLElement>(
            '.session-select[tabindex="0"]'
          );
      if (target) target.focus({ preventScroll: true });
      else
        this.renderRoot
          .querySelector<HTMLElement>('list-toolbar')
          ?.shadowRoot?.querySelector<HTMLElement>('sl-input')
          ?.focus();
      this.listScroll?.();
      if (target) measureSession('back', started, { scope: 'account' });
    });
  }

  private selectSession(sessionId: string): void {
    if (sessionId === this.selectedSessionId) {
      // Preserve the focused turn when the observer echoes the selected ID.
      return;
    }
    this.selectedSessionId = sessionId;
    // Picking another session is not landing on a turn any more.
    this.focusTurnId = null;
    this.focusArtifactId = null;
    this.syncUrl({ push: true });
    void this.focusSelectedDetail();
    // Observer loads activity/events for the selection; avoid a duplicate
    // parent getAccountRuntimeSessionDetail fetch.
  }

  /**
   * Open the session detail at the turn a snippet came from.
   *
   * The corpus names the turn (its source id), the transcript scrolls to it,
   * and the location records both, so the answer to "where did that happen"
   * is a link rather than a two hour session to scroll through. Kinds that
   * have no turn in the transcript still open the session; they just omit
   * the turn so the page does not pretend it jumped.
   */
  private snippetJumpsToTurn(snippet: SessionSearchSnippet): boolean {
    return TURN_JUMP_KINDS.has(snippet.source_kind);
  }

  /**
   * The timeline row a snippet opens at. An artifact hit names its deposit
   * row (`activity_id`), so the location is right as soon as the timeline
   * draws artifact rows; until it does, the hit keeps the "Opens the
   * session" hint rather than claiming a jump it cannot make.
   */
  private snippetTurnId(snippet: SessionSearchSnippet): string | null {
    if (snippet.source_kind === 'artifact') {
      return snippet.artifact?.activity_id ?? null;
    }
    return this.snippetJumpsToTurn(snippet) ? snippet.source_id : null;
  }

  private openSnippet(
    result: SessionSearchResult,
    snippet: SessionSearchSnippet
  ) {
    this.selectedSessionId = result.runtime_session_id;
    this.focusTurnId = this.snippetTurnId(snippet);
    // A snippet lands on its own turn; an ?artifact= from an earlier landing
    // (possibly of another session) must not ride along in the URL.
    this.focusArtifactId = null;
    this.syncUrl({ push: true });
    void this.focusSelectedDetail();
  }

  /**
   * The location a snippet opens, as a real href so cmd/middle-click opens it
   * in a new tab and the link can be copied.
   */
  private snippetHref(
    result: SessionSearchResult,
    snippet: SessionSearchSnippet
  ): string {
    const url = new URL(window.location.href);
    url.searchParams.set('sessionId', result.runtime_session_id);
    url.searchParams.delete('spawn_id');
    const turn = this.snippetTurnId(snippet);
    if (turn) url.searchParams.set('turn', turn);
    else url.searchParams.delete('turn');
    url.searchParams.delete('artifact');
    return this.sessionLink(url);
  }

  private searchSessionHref(id: string): string {
    const url = new URL(window.location.href);
    url.searchParams.set('sessionId', id);
    url.searchParams.delete('spawn_id');
    url.searchParams.delete('turn');
    url.searchParams.delete('artifact');
    return this.sessionLink(url);
  }

  private sessionLink(url: URL): string {
    if (isNewConsole()) {
      url.searchParams.delete('q');
      url.searchParams.delete('searchRef');
    }
    return consoleHref(`${url.pathname}${url.search}`);
  }

  private openSearchSession(event: MouseEvent, id: string): void {
    if (
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    )
      return;
    event.preventDefault();
    this.resultOrigin = event.currentTarget as HTMLElement;
    this.selectedSessionId = id;
    this.focusTurnId = null;
    this.focusArtifactId = null;
    this.syncUrl({ push: true });
    void this.focusSelectedDetail();
  }

  private readerSessions() {
    const results = this.searchResultSessions();
    if (
      !(
        this.searchLoading ||
        this.searchDebounce !== null ||
        this.searchError
      ) ||
      !this.selectedSessionId ||
      results.some((row) => row.id === this.selectedSessionId)
    )
      return results;
    const selected = [...this.previousMatches, ...this.observerSessions()].find(
      (row) => row.id === this.selectedSessionId
    );
    return selected ? [...results, selected] : results;
  }

  private get selectedSearchSessionVisible(): boolean {
    return (
      !!this.selectedSessionId &&
      this.readerSessions().some((row) => row.id === this.selectedSessionId)
    );
  }

  private handleSnippetClick(
    event: MouseEvent,
    result: SessionSearchResult,
    snippet: SessionSearchSnippet
  ): void {
    if (
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    this.resultOrigin = event.currentTarget as HTMLElement;
    this.openSnippet(result, snippet);
  }

  /**
   * Source type choices: every kind the console can name, plus any kind seen
   * on a loaded page (a newer product the table does not list yet) and the
   * current filter, so a linked filter is never shown as blank.
   */
  /** Grows only, so the option list never shrinks under the select. */
  private seenSourceTypes = new Set<string>(BASE_SOURCE_TYPES);

  private sourceTypeOptions(): string[] {
    for (const row of this.sessions?.items ?? []) {
      const location = row.terminal_location;
      if (location)
        this.seenWorkspaces.set(
          location.workspace_id,
          location.workspace_label || location.workspace_id
        );
      if (row.session_source_type) {
        this.seenSourceTypes.add(row.session_source_type);
      }
    }
    if (this.sessionSourceType !== 'all') {
      this.seenSourceTypes.add(this.sessionSourceType);
    }
    return [...this.seenSourceTypes];
  }

  private sourceTypeLabel(kind: string): string {
    return AGENT_KIND_PRESENTATION[kind]?.label ?? this.getSourceLabel(kind);
  }

  private formatNumber(value: number | null | undefined): string {
    return typeof value === 'number' ? value.toLocaleString() : '0';
  }

  /**
   * The honest count every other collection page states, in the same place:
   * how many sessions the filters matched. Empty while the first page is in
   * flight so the bar never claims "0 sessions" before the answer arrives.
   */
  private get sessionCountLabel(): string {
    if (this.isSearching) {
      if (this.searchLoading || (!this.searchResults && !this.foundSessions)) {
        return '';
      }
      if (this.foundSessions) {
        const shown = this.foundSessions.items.length;
        return this.foundSessions.has_more
          ? `${shown.toLocaleString()} matching sessions loaded`
          : `${shown.toLocaleString()} matching session${shown === 1 ? '' : 's'}`;
      }
      const matched = this.searchResults!.total;
      return `${this.formatNumber(matched)} matching session${
        matched === 1 ? '' : 's'
      }`;
    }
    if (this.loading || !this.sessions) {
      return '';
    }
    const shown = this.sessions.items.length;
    const total = this.sessions.total;
    if (total == null) return `${shown.toLocaleString()} sessions loaded`;
    // While a page is truncated the count must not claim rows it has not
    // listed: "Showing 50 of 120", then "120 sessions" once every row is here.
    if (shown < total) {
      return `${shown.toLocaleString()} of ${total.toLocaleString()} sessions`;
    }
    return `${total.toLocaleString()} session${total === 1 ? '' : 's'}`;
  }

  private formatDateTime(value: string | null | undefined): string {
    if (!value) {
      return 'Unknown';
    }
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: 'numeric',
      minute: '2-digit',
    }).format(parseUTCDate(value));
  }

  private getSessionDisplayName(session: RuntimeSessionSummary): string {
    return (
      session.alias ??
      session.runtime_principal_name ??
      session.flow_name ??
      session.session_reference ??
      `${this.getSourceLabel(session.session_source_type)} ${session.session_source_id}`
    );
  }

  /** The one agent state from the server's `turn_state` (D35). */
  private getSessionVariant(
    session: RuntimeSessionSummary
  ): 'success' | 'warning' | 'neutral' {
    return agentStateChip(session).variant;
  }

  private getSessionLabel(session: RuntimeSessionSummary): string {
    return agentStateChip(session).label;
  }

  private getSourceLabel(sourceType: string | null | undefined): string {
    if (!sourceType) {
      return 'Session';
    }
    if (sourceType === 'flow_execution') {
      return 'Flow execution';
    }
    return sourceType
      .split(/[_-]+/g)
      .filter(Boolean)
      .map((segment) => segment.charAt(0).toUpperCase() + segment.slice(1))
      .join(' ');
  }

  private async endSelectedSession(): Promise<void> {
    if (!this.detail?.session || this.detail.session.ended_at) {
      return;
    }
    const session = this.detail.session;
    this.actionLoading = true;
    try {
      const done = await confirmEndSession(
        {
          id: session.id,
          title: this.getSessionDisplayName(session),
          source: session.session_source_type,
        },
        'Ended from the sessions list'
      );
      if (!done) return;
      showToast(
        done.message,
        done.done === 'ended' && done.agent ? 'warning' : 'success'
      );
      await this.loadSessions();
    } catch (error) {
      console.error('Failed to end session:', error);
      this.error =
        error instanceof Error ? error.message : 'Failed to update session';
    } finally {
      this.actionLoading = false;
    }
  }

  private get extraFilters() {
    const active: { label: string; clear: () => void }[] = [];
    if (this.sessionSourceType !== 'all')
      active.push({
        label: this.sourceTypeLabel(this.sessionSourceType),
        clear: () => {
          this.sessionSourceType = 'all';
        },
      });
    if (this.status !== 'all')
      active.push({
        label:
          this.status === 'active'
            ? 'Open'
            : this.status === 'ended'
              ? 'Ended'
              : this.status,
        clear: () => {
          this.status = 'all';
        },
      });
    if (this.workspaceId)
      active.push({
        label:
          'Workspace · ' +
          (this.seenWorkspaces.get(this.workspaceId) || this.workspaceId) +
          (this.isSearching ? ' (paused)' : ''),
        clear: () => {
          this.workspaceId = '';
        },
      });
    if (this.hasArtifacts !== 'all')
      active.push({
        label:
          this.hasArtifacts === 'any'
            ? 'Any artifact'
            : ARTIFACT_GROUP_LABELS[this.hasArtifacts as ArtifactKindGroup] ||
              this.hasArtifacts,
        clear: () => {
          this.hasArtifacts = 'all';
        },
      });
    if (this.sort !== 'last_activity')
      active.push({
        label:
          'Sort · ' +
          { started: 'Started', cost: 'Cost', requests: 'Requests' }[
            this.sort
          ] +
          (this.isSearching ? ' (paused)' : ''),
        clear: () => {
          this.sort = 'last_activity';
        },
      });
    return active;
  }

  private hasActiveFilters(): boolean {
    return (
      this.sort !== 'last_activity' ||
      this.selectedRange !== 'last-30' ||
      this.searchQuery !== '' ||
      this.sessionSourceType !== 'all' ||
      this.status !== 'all' ||
      this.workspaceId !== '' ||
      this.hasArtifacts !== 'all'
    );
  }

  private emptySessionsText(): string {
    if (this.hasArtifacts !== 'all') {
      const label =
        ARTIFACT_GROUP_LABELS[this.hasArtifacts as ArtifactKindGroup];
      const what =
        this.hasArtifacts === 'any' || !label
          ? 'artifacts'
          : label.toLowerCase();
      return `No sessions with ${what} matched. Agents save transcripts, screenshots and files with the deposit_artifact tool or the API; widen the range or reset the filters to see other sessions.`;
    }
    return this.hasActiveFilters()
      ? 'No sessions matched the current filters.'
      : 'No sessions yet. A session is recorded automatically the first time an onboarded agent makes a model or tool call through the gateway. Onboard an agent from the Agents page to see your first one.';
  }

  /**
   * How far the corpus reaches inside the range being searched, when it stops
   * short of it.
   *
   * The endpoint publishes the newest content it has indexed for the account,
   * and the corpus fills forward, so a marker that falls inside the requested
   * range means the newer part of that range cannot match yet. Saying so is
   * the difference between "nothing matched" and "nothing is indexed".
   */
  private partialCoverageThrough(): string | null {
    const marker = this.searchResults?.indexed_through ?? null;
    if (!marker) {
      return null;
    }
    const markerTime = parseUTCDate(marker).getTime();
    if (Number.isNaN(markerTime)) {
      return null;
    }
    const start = this.rangeStartIso();
    const startTime = start ? new Date(start).getTime() : null;
    const end = this.rangeEndIso();
    const endTime = end ? new Date(end).getTime() : Date.now();
    if (startTime !== null && markerTime < startTime) {
      return null;
    }
    if (markerTime >= endTime) {
      return null;
    }
    return marker;
  }

  /**
   * How far back the corpus reaches, when it stops inside the range searched.
   *
   * The companion to the marker above, and the one that matters on a
   * deployment that has not run the backfill: indexing happens on write, so
   * the corpus begins on the day search was deployed and every session older
   * than that is absent rather than unmatched. A reader cannot tell those
   * apart from a result count, and the difference is the whole question they
   * are asking. Nothing is shown once the backfill reports it walked the
   * retained history: at that point an empty answer really does mean nobody
   * did that.
   */
  private coverageFloorFrom(): string | null {
    const results = this.searchResults;
    if (!results || results.backfill_complete) {
      return null;
    }
    const marker = results.indexed_from ?? null;
    if (!marker) {
      return null;
    }
    const markerTime = parseUTCDate(marker).getTime();
    if (Number.isNaN(markerTime)) {
      return null;
    }
    const start = this.rangeStartIso();
    // An unbounded range starts before any corpus, so any floor is inside it.
    const startTime = start ? new Date(start).getTime() : null;
    if (startTime !== null && markerTime <= startTime) {
      return null;
    }
    // A floor past the end of the range is not suppressed: it means none of
    // the range is indexed, which is the strongest version of this warning,
    // not the absence of one. renderSearchNotices() says so in its own words.
    return marker;
  }

  /**
   * Whether the corpus starts after the end of the range being searched.
   *
   * Then nothing in the range is indexed at all, so an empty answer carries
   * no information about what happened: it is a statement about the corpus.
   */
  private searchedRangeEndsBelowFloor(): boolean {
    const marker = this.coverageFloorFrom();
    if (!marker) {
      return false;
    }
    const end = this.rangeEndIso();
    const endTime = end ? new Date(end).getTime() : Date.now();
    return parseUTCDate(marker).getTime() > endTime;
  }

  /**
   * What the search could not do, in the endpoint's own words.
   *
   * The response carries a degraded block; an answer that ranked on keywords
   * alone says so rather than letting the reader assume the semantic half ran.
   */
  private degradedNotice(): string | null {
    const degraded = this.searchResults?.degraded;
    if (!degraded || degraded.reasons.length === 0) {
      return null;
    }
    return (
      degraded.detail ??
      'Semantic ranking did not run for this answer; these are keyword results.'
    );
  }

  /** Whether the answer was keyword-only because the account never opted in. */
  private semanticNotEnabled(): boolean {
    return (
      this.searchResults?.degraded?.reasons?.includes('semantic_not_enabled') ??
      false
    );
  }

  private toggleEmbeddingSettings(): void {
    this.embeddingSettingsOpen = !this.embeddingSettingsOpen;
  }

  /**
   * A saved opt in changes what the current search can do, so ask again
   * rather than leave a stale "not opted in" notice on screen.
   */
  private handleEmbeddingChanged(): void {
    if (this.searchQuery.trim()) {
      void this.loadSearchResults();
    }
  }

  private renderEmbeddingSettings() {
    return html`
      <button
        type="button"
        class="embedding-settings-toggle"
        data-testid="embedding-settings-toggle"
        aria-expanded=${this.embeddingSettingsOpen ? 'true' : 'false'}
        @click=${this.toggleEmbeddingSettings}
      >
        ${
          this.embeddingSettingsOpen
            ? 'Hide semantic search settings'
            : 'Semantic search settings'
        }
      </button>
      ${disclose(
        this.embeddingSettingsOpen,
        () =>
          html`<session-embedding-settings
            class="embedding-settings"
            @session-embedding-changed=${this.handleEmbeddingChanged}
          ></session-embedding-settings>`
      )}
    `;
  }

  private renderShareSearch() {
    const share = new URL(window.location.href);
    share.searchParams.set('q', this.searchQuery.trim());
    return html`
      <sl-copy-button
        data-share-search
        .value=${share.href}
        copy-label="Copy link including search text"
        success-label="Search link copied"
        ><span slot="copy-icon"
          >Copy link including search text</span
        ></sl-copy-button
      >
    `;
  }

  private renderSearchNotices() {
    const coverage = this.partialCoverageThrough();
    const floor = this.coverageFloorFrom();
    const floorCoversNothing = this.searchedRangeEndsBelowFloor();
    const degraded = this.degradedNotice();
    if (!coverage && !floor && !degraded) {
      return '';
    }
    // One muted line rather than stacked alerts: the reach of the index is
    // context for the count, not a problem with the answer. Only "nothing in
    // this range is indexed" stays a warning, since then an empty answer
    // means nothing at all.
    const metaParts = [];
    if (floor && !floorCoversNothing) {
      metaParts.push(
        html`<span
          data-testid="coverage-floor-notice"
          title="Sessions older than this are not indexed yet, so they cannot match. An operator switches on the history backfill to widen this."
          >Search reaches back to ${this.formatDateTime(floor)}</span
        >`
      );
    }
    if (coverage) {
      metaParts.push(
        html`<span
          data-testid="coverage-notice"
          title="The newest content the index holds for this account."
          >indexed through ${this.formatDateTime(coverage)}</span
        >`
      );
    }
    return html`
      <div class="search-notices">
        ${
          floor && floorCoversNothing
            ? html`<sl-alert
                variant="warning"
                open
                data-testid="coverage-floor-notice"
              >
                <sl-icon slot="icon" name="clock-history"></sl-icon>
                Nothing in this date range is indexed: search reaches back only
                to ${this.formatDateTime(floor)}. An empty answer here means not
                indexed, not that nothing happened. An operator switches on the
                history backfill to widen this.
              </sl-alert>`
            : ''
        }
        ${
          metaParts.length
            ? html`<p class="search-meta" data-testid="search-meta">
                ${metaParts.map((part, i) => html`${i ? ' · ' : ''}${part}`)}
              </p>`
            : ''
        }
        ${
          degraded
            ? html`
                <sl-alert variant="warning" open data-testid="degraded-notice">
                  <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                  ${degraded}
                  ${
                    this.semanticNotEnabled() && !this.embeddingSettingsOpen
                      ? html`<sl-button
                          size="small"
                          variant="text"
                          data-testid="open-embedding-settings"
                          @click=${() => {
                            this.embeddingSettingsOpen = true;
                          }}
                          >Turn on semantic search</sl-button
                        >`
                      : nothing
                  }
                </sl-alert>
              `
            : ''
        }
      </div>
    `;
  }

  /**
   * Labels and cue time of an artifact match, so a transcript hit says which
   * site it came from and where in the recording it is.
   */
  private renderArtifactMeta(snippet: SessionSearchSnippet) {
    const artifact = snippet.artifact;
    if (snippet.source_kind !== 'artifact' || !artifact) return '';
    const labels = Object.entries(artifact.labels || {}).map(([key, value]) =>
      Array.isArray(value) ? `${key}: ${value.join(', ')}` : `${key}: ${value}`
    );
    return html`
      ${labels.map(
        (label) =>
          html`<sl-badge
            variant="primary"
            pill
            data-testid="snippet-artifact-label"
            >${label}</sl-badge
          >`
      )}
      ${
        typeof artifact.cue_start === 'number'
          ? html`<span data-testid="snippet-cue-start"
              >from ${formatCueStart(artifact.cue_start)}</span
            >`
          : ''
      }
    `;
  }

  /** The readable reason a snippet matched, with the role when there is one. */
  private matchTag(snippet: SessionSearchSnippet): string {
    const artifact = snippet.artifact;
    if (snippet.source_kind === 'artifact' && artifact) {
      const kind = artifact.kind
        ? (ARTIFACT_KIND_LABELS[artifact.kind] ?? artifact.kind)
        : 'Artifact';
      return artifact.name ? `${kind} · ${artifact.name}` : kind;
    }
    const label = MATCH_TAG_LABELS[snippet.source_kind] ?? snippet.source_kind;
    return snippet.role ? `${label} · ${snippet.role}` : label;
  }

  /**
   * Render one snippet's text.
   *
   * The server marks the matching terms with mark tags around text that is
   * whatever an agent said, so the text is rendered as text and only the
   * marker positions are honoured. Nothing captured is ever rendered as
   * markup.
   */
  private renderSnippetText(snippet: SessionSearchSnippet) {
    if (!snippet.text) {
      return html`<span class="snippet-text muted"
        >No stored text for this match (${snippet.redaction_state}). Open the
        session to see the turn.</span
      >`;
    }
    const parts = joinSplitMarks(this.snippetBody(snippet)).split(
      /<mark>|<\/mark>/
    );
    return html`<span class="snippet-text"
      >${parts.map((part, index) =>
        index % 2 === 1 ? html`<mark>${part}</mark>` : part
      )}</span
    >`;
  }

  /**
   * The snippet text without the artifact header lines (kind, name, labels)
   * that the badges already show. A header line that carries a marked term
   * stays, since it is why the chunk matched.
   */
  private snippetBody(snippet: SessionSearchSnippet): string {
    const text = snippet.text ?? '';
    const artifact = snippet.artifact;
    if (snippet.source_kind !== 'artifact' || !artifact) return text;
    const header = artifactHeaderLines(artifact);
    const lines = text.split('\n');
    let skip = 0;
    while (
      skip < lines.length - 1 &&
      !lines[skip].includes('<mark>') &&
      lines[skip].trim() &&
      header.some((line) => line.endsWith(lines[skip].trim()))
    ) {
      skip += 1;
    }
    return lines.slice(skip).join('\n');
  }

  private searchResultTitle(result: SessionSearchResult): string {
    return (
      result.title ||
      result.session_reference ||
      result.session_source_id ||
      'Untitled session'
    );
  }

  private renderSearchResult(result: SessionSearchResult) {
    return html`
      <sl-card data-testid=${`search-result-${result.runtime_session_id}`}>
        <div class="search-result-header">
          <div class="session-item-title">
            <a
              href=${this.searchSessionHref(result.runtime_session_id)}
              @click=${(event: MouseEvent) => this.openSearchSession(event, result.runtime_session_id)}
              >${this.searchResultTitle(result)}</a
            >
          </div>
          <div class="search-result-meta">
            ${result.matched_chunk_count ? `${result.matched_chunk_count} match${result.matched_chunk_count === 1 ? '' : 'es'}` : 'Session'}
            ·
            <span
              title=${this.formatDateTime(
                result.last_match_at ?? result.started_at
              )}
              >${
                (result.last_match_at ?? result.started_at)
                  ? formatRelativeTime(
                      (result.last_match_at ?? result.started_at) as string
                    )
                  : 'Unknown'
              }</span
            >
          </div>
        </div>
        <div class="snippet-list">
          ${result.snippets.length ? html`<span class="muted" data-search-kind="content">Content</span>` : html`<span class="muted" data-search-kind="identity">Name or ID</span>`}
          ${result.snippets.map(
            (snippet) => html`
              <a
                class="snippet"
                href=${this.snippetHref(result, snippet)}
                data-testid=${`snippet-${snippet.document_id}`}
                @click=${(event: MouseEvent) =>
                  this.handleSnippetClick(event, result, snippet)}
              >
                <div class="snippet-header">
                  <sl-badge variant="neutral" pill
                    >${this.matchTag(snippet)}</sl-badge
                  >
                  ${this.renderArtifactMeta(snippet)}
                  <span title=${this.formatDateTime(snippet.occurred_at)}
                    >${
                      snippet.occurred_at
                        ? formatRelativeTime(snippet.occurred_at)
                        : 'Unknown'
                    }</span
                  >
                </div>
                ${this.renderSnippetText(snippet)}
                ${
                  this.snippetJumpsToTurn(snippet)
                    ? ''
                    : html`<div class="snippet-open-hint">
                        Opens the session
                      </div>`
                }
              </a>
            `
          )}
        </div>
      </sl-card>
    `;
  }

  /**
   * The list failed to load. Say so once, offer a retry, and show nothing
   * else: the first-run empty state and the live pill under an error read
   * as "you have no sessions", which is not what happened.
   */
  private renderLoadError() {
    return html`
      <sl-card>
        <div class="empty-state" role="alert" data-testid="sessions-load-error">
          <sl-icon name="exclamation-triangle"></sl-icon>
          <div>
            Sessions could not be loaded. Check your connection and try again.
          </div>
          <sl-button
            size="small"
            data-testid="sessions-retry"
            @click=${() => void this.loadSessions()}
            >Retry</sl-button
          >
        </div>
      </sl-card>
    `;
  }

  private async loadMoreFound(): Promise<void> {
    if (!this.foundSessions?.has_more) return;
    const seq = ++this.searchSequence;
    this.searchController?.abort();
    this.searchController = new AbortController();
    try {
      const page = await findRuntimeSessions(
        {
          ...this.buildListParams(),
          query: this.searchQuery.trim(),
          limit: SEARCH_RESULT_LIMIT,
          offset: this.foundSessions.next_offset ?? 0,
        },
        this.searchController.signal
      );
      if (seq !== this.searchSequence || !this.foundSessions) return;
      this.searchResults = page.content_search
        ? {
            ...page.content_search,
            results: [
              ...(this.searchResults?.results ?? []),
              ...page.content_search.results,
            ],
          }
        : this.searchResults;
      if (
        page.items.some(sessionCostWithheld) ||
        page.related_sessions?.some(sessionCostWithheld)
      ) {
        this.costRefused = true;
      }
      this.foundSessions = {
        ...page,
        items: [
          ...new Map(
            [...this.foundSessions.items, ...page.items].map((row) => [
              row.id,
              row,
            ])
          ).values(),
        ],
        related_sessions: [
          ...new Map(
            [
              ...(this.foundSessions.related_sessions ?? []),
              ...(page.related_sessions ?? []),
            ].map((row) => [row.id, row])
          ).values(),
        ],
        matching_snippets: {
          ...this.foundSessions.matching_snippets,
          ...page.matching_snippets,
        },
        matching_turns: {
          ...this.foundSessions.matching_turns,
          ...page.matching_turns,
        },
      };
    } catch (error) {
      if (seq === this.searchSequence) this.searchError = String(error);
    }
  }

  private renderLoadedTitles() {
    const loaded = this.sessions?.items ?? [];
    if (!loaded.length) return nothing;
    const query = this.searchQuery.trim().toLowerCase();
    const matches = loaded.filter((row) =>
      row.title?.toLowerCase().includes(query)
    );
    return html`<div data-testid="loaded-titles">
      <p role="status">
        ${matches.length} title matches in ${loaded.length} loaded sessions.
      </p>
      ${matches.map((row) => html`<p><a href=${this.loadedSessionHref(row.id)} @click=${(event: MouseEvent) => this.openSearchSession(event, row.id)}>${row.title} ↗</a></p>`)}
    </div>`;
  }

  private loadedSessionHref(id: string): string {
    const url = new URL(this.searchSessionHref(id), window.location.origin);
    url.searchParams.delete('q');
    return url.pathname + url.search;
  }

  private renderPreviousMatches() {
    if (!this.previousMatches.length) return nothing;
    return html`<details open data-previous-matches>
      <summary>Previous results</summary>
      ${this.previousMatches.map((row) => html`<p><a href=${this.loadedSessionHref(String(row.id))} @click=${(event: MouseEvent) => this.openSearchSession(event, String(row.id))}>${row.title || row.id}</a></p>`)}
    </details>`;
  }

  private renderSearchResults() {
    // A keystroke makes searchQuery non-empty immediately, while the request
    // waits behind the debounce. Until a response (or error) exists, this is
    // still in flight: claiming "nothing matched" would be a lie.
    if (
      this.searchLoading ||
      (!this.searchResults && !this.foundSessions && !this.searchError)
    ) {
      return html`
        <sl-card>
          <div class="loading-state" data-testid="search-loading">
            <sl-spinner></sl-spinner>
            <div>Searching session content...</div>
          </div>
          ${this.renderLoadedTitles()}${this.renderPreviousMatches()}
        </sl-card>
      `;
    }

    const error = this.searchError
      ? html`
          <sl-alert variant="danger" open data-testid="search-error">
            <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
            <span title=${this.searchError}
              >Search is unavailable right now. Try again in a moment.</span
            >
            <sl-button
              size="small"
              variant="text"
              data-testid="search-retry"
              @click=${() => void this.loadSearchResults()}
              >Retry</sl-button
            >
          </sl-alert>
        `
      : nothing;

    if (this.foundSessions?.items.length) {
      const found = this.foundSessions;
      const summaries = new Map(
        [...found.items, ...(found.related_sessions ?? [])].map((row) => [
          row.id,
          row,
        ])
      );
      const content = new Map(
        (this.searchResults?.results ?? []).map((row) => [
          row.runtime_session_id,
          row,
        ])
      );
      const rows = sessionTree(
        [...summaries.values()].map(normalizeObservedSession),
        this.searchExpanded,
        new Set(found.items.map((row) => row.id))
      );
      return html`<div class="search-results">
        ${found.search_warning ? html`<p role="status">${found.search_warning}</p>` : nothing}
        ${rows.map(
          ({ session, depth, children, expanded, runningChildren }) => {
            const result =
              content.get(session.id) ??
              ({
                runtime_session_id: session.id,
                title: session.title,
                session_source_type: session.sourceType,
                session_source_id: session.sourceId,
                session_reference: session.sessionReference,
                started_at: session.startedAt,
                last_activity_at: session.lastActivityAt,
                score: 0,
                best_chunk_rank: 0,
                matched_chunk_count: 0,
                first_match_at: null,
                last_match_at: null,
                match_reason: 'keyword',
                snippets: [],
              } as SessionSearchResult);
            return html`<div
              style=${`margin-inline-start:${Math.min(depth, 6) * 16}px`}
            >
              ${session.parentSessionId ? html`<div class="search-meta">Subagent of ${summaries.get(session.parentSessionId)?.title || session.parentSessionId.slice(0, 8)}</div>` : nothing}
              ${this.renderSearchResult(result)}
              ${session.firstPrompt ? html`<div class="search-meta" title=${session.firstPrompt}>${session.firstPrompt.slice(0, 120)}</div>` : nothing}
              ${session.cwd ? html`<div class="search-meta">${session.cwd}</div>` : nothing}
              ${session.agentId ? html`<sl-button size="small" variant="text" @click=${() => openTalkWindow({ id: session.agentId! }, session.id, { sourceContext: 'sessions-search' })}>Talk</sl-button>` : nothing}
              ${
                children
                  ? html`<sl-button
                      size="small"
                      variant="text"
                      aria-expanded=${expanded}
                      @click=${() => {
                        const next = new Set(this.searchExpanded);
                        if (next.has(session.id)) next.delete(session.id);
                        else next.add(session.id);
                        this.searchExpanded = next;
                      }}
                      >${expanded ? 'Hide' : 'Show'} ${children}
                      subagents${runningChildren ? ` · ${runningChildren} running` : ''}</sl-button
                    >`
                  : nothing
              }
            </div>`;
          }
        )}
        ${found.related_truncated ? html`<p>Some related sessions are omitted. Search by title or ID to find them.</p>` : nothing}
        ${found.has_more ? html`<sl-button @click=${() => void this.loadMoreFound()}>Load more matches</sl-button>` : nothing}
      </div>`;
    }
    const results = this.searchResults?.results ?? [];
    if (this.searchError && !results.length)
      return html`${error}${this.renderLoadedTitles()}${this.renderPreviousMatches()}`;
    if (results.length === 0) {
      return html`
        <sl-card>
          <div class="empty-state" data-testid="search-empty">
            <sl-icon name="search"></sl-icon>
            <div>
              ${this.foundSessions?.has_more ? 'No matches on this page.' : 'No sessions matched.'}
              Searched titles, first prompts, directories, agents, IDs and
              captured content in the selected filters.
            </div>
            ${this.foundSessions?.has_more ? html`<sl-button @click=${() => void this.loadMoreFound()}>Load more matches</sl-button>` : nothing}
          </div>
        </sl-card>
      `;
    }

    return html`
      ${error}
      <div class="search-results">
        ${results.map((result) => this.renderSearchResult(result))}
      </div>
    `;
  }

  /**
   * The matched sessions as list rows for the observer, so opening a snippet
   * can show a session the current list page never carried.
   *
   * Prefer the list summary when we already have it: that row carries the
   * ledger the observer toolbar prints. A reconstructed identity row would
   * render as "0 tokens · $0.00" for a session that spent real money.
   */
  private searchResultSessions(): Array<Record<string, unknown>> {
    if (this.foundSessions) {
      const listed = new Map(
        (this.sessions?.items ?? []).map((row) => [row.id, row])
      );
      return [
        ...this.foundSessions.items,
        ...(this.foundSessions.related_sessions ?? []),
      ].map((row) => {
        const previous = listed.get(row.id);
        // A finder may return identity alone. Keep the known ledger only
        // until a newer usage projection (including a refusal) arrives.
        if (
          !previous ||
          [
            'estimated_cost',
            'cost_is_known',
            'cost_withheld',
            'token_usage',
            'total_requests',
          ].some((key) => key in row)
        )
          return { ...row };
        return { ...previous, ...row };
      });
    }
    const listedById = new Map(
      (this.sessions?.items ?? []).map((row) => [row.id, row])
    );
    return (this.searchResults?.results ?? []).map((result) => {
      const listed = listedById.get(result.runtime_session_id);
      if (listed) {
        return listed as unknown as Record<string, unknown>;
      }
      return {
        id: result.runtime_session_id,
        session_source_type: result.session_source_type,
        session_source_id: result.session_source_id,
        session_reference: result.session_reference,
        title: result.title,
        started_at: result.started_at,
        last_activity_at: result.last_activity_at,
      };
    });
  }

  private renderListPreview() {
    return html`
      <div class="session-list-preview">
        <div aria-busy="true" data-testid="sessions-list-preview">
          <div aria-hidden="true">
            ${Array.from(
              { length: 4 },
              () => html`
                <div class="session-preview-row">
                  <span class="session-preview-title"></span>
                  <span class="session-preview-source"></span>
                  <span class="session-preview-metrics"></span>
                </div>
              `
            )}
          </div>
        </div>
        <p class="session-preview-status" role="status">Loading sessions…</p>
      </div>
    `;
  }

  private renderObserver(sessions: Array<Record<string, unknown>> | unknown[]) {
    return html`
      <preloop-session-observer
        scope="account"
        .hideCost=${this.costRefused}
        hideListSearch
        .autoSelect=${false}
        .hideSidebar=${this.isSearching}
        .listDetail=${true}
        .serverOrdered=${true}
        .showDetail=${!!this.selectedSessionId}
        @session-list-back=${() => this.backToList()}
        @session-detail-requested=${() => {
          if (this.selectedSessionId) void this.focusSelectedDetail();
        }}
        .sessions=${sessions}
        .emptyText=${this.emptySessionsText()}
        .selectedSessionId=${this.selectedSessionId}
        .focusTurnId=${this.focusTurnId}
        .focusArtifactId=${this.focusArtifactId}
        .syncModeToUrl=${true}
        layout="full"
        defaultReplayMode="conversation"
        .features=${{
          summaries: true,
          optimization: this.featureFlags.session_optimization === true,
          auditLinks: true,
          liveFollow: true,
          endSession: true,
          // On here and nowhere else: this is the page where reading one
          // session and wanting the one that went the same way is the
          // actual task. The panel stays collapsed until asked, and an
          // account with no embedded sessions gets a sentence saying so
          // rather than an empty box.
          similarSessions: true,
          // Shown only when the server lists an online desktop endpoint
          // for the session (#870); inert otherwise.
          liveDesktop: true,
        }}
        @pinned-session-loaded=${(
          event: CustomEvent<RuntimeSessionSummary>
        ) => {
          if (event.detail.id === this.selectedSessionId)
            this.investigationSession = event.detail;
        }}
        @session-selected=${(event: CustomEvent) => {
          if (
            event.detail.sessionId === this.selectedSessionId &&
            event.detail.userInitiated
          ) {
            void this.focusSelectedDetail();
          } else {
            this.selectSession(event.detail.sessionId);
          }
        }}
        >${!this.isSearching ? html`<div slot="list-footer">${this.sessions?.related_truncated ? html`<p>Some related sessions are omitted. Search by title or ID to find them.</p>` : nothing}${this.renderLoadMoreSessions()}</div>` : nothing}</preloop-session-observer
      >
    `;
  }

  /**
   * The "Load more sessions" control, shown only while the list is truncated
   * against the server's `total`. Mirrors the Artifacts list: a single button
   * with a loading state and an inline error that keeps the rows already
   * loaded.
   */
  private renderLoadMoreSessions() {
    if (!this.sessions) return nothing;
    const total = this.sessions.total;
    if (total == null ? !this.sessions.has_more : this.nextListOffset >= total)
      return nothing;
    return html`
      <div class="more">
        <sl-button
          size="small"
          ?loading=${this.loadingMore}
          ?disabled=${this.listLoadInFlight}
          @click=${() => this.loadMoreSessions()}
          data-testid="load-more-sessions"
          >Load more sessions</sl-button
        >
        ${
          this.moreError
            ? html`<span class="error" role="alert" data-testid="more-error"
                >${this.moreError}</span
              >`
            : nothing
        }
      </div>
    `;
  }

  private renderModelBreakdown(models: RuntimeSessionModelUsage[]) {
    if (models.length === 0) {
      return html`
        <div class="empty-state">
          <sl-icon name="cpu"></sl-icon>
          <div>No model usage was recorded for this session.</div>
        </div>
      `;
    }

    return html`
      <div class="breakdown-list">
        <div class="breakdown-header">
          <div>Model</div>
          <div class="cell-numeric">Requests</div>
          <div class="cell-numeric">Tokens</div>
          <div class="cell-numeric">Cost</div>
        </div>
        ${models.map(
          (model) => html`
            <div class="breakdown-row">
              <div>
                <div class="session-item-title">
                  ${model.model_alias || 'Unnamed model'}
                </div>
                <div class="session-item-meta">
                  ${model.provider_name || 'Unknown provider'}
                </div>
              </div>
              <div class="cell-numeric">
                ${this.formatNumber(model.request_count)}
              </div>
              <div class="cell-numeric">
                <token-figures
                  .usage=${model.token_usage}
                  expanded
                ></token-figures>
              </div>
              <div class="cell-numeric">
                ${this.sessionCosts.figure(model, this.costRefused ? WITHHELD_SESSION_COST : this.detail?.session)}
              </div>
            </div>
          `
        )}
      </div>
    `;
  }

  private renderGatewayField(label: string, value: unknown) {
    return html`
      <div>
        <div class="gateway-event-label">${label}</div>
        <div class="gateway-event-value">${value ?? 'n/a'}</div>
      </div>
    `;
  }

  private formatGatewayPayload(payload: unknown): string {
    return JSON.stringify(payload, null, 2);
  }

  private formatGatewayLabel(value?: string | null): string {
    if (!value) {
      return 'Unknown';
    }
    return value
      .split('_')
      .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
      .join(' ');
  }

  private formatGatewayTokens(tokens?: number | null): string {
    if (typeof tokens !== 'number' || Number.isNaN(tokens)) {
      return '0';
    }
    return tokens.toLocaleString();
  }

  private getGatewayOutcomeVariant(outcome?: string | null) {
    if (outcome === 'error') {
      return 'danger';
    }
    if (outcome === 'budget_denied' || outcome === 'model_not_allowed') {
      return 'warning';
    }
    if (outcome === 'success') {
      return 'success';
    }
    return 'neutral';
  }

  private getGatewayPreviewMessages(
    payload: FlowGatewayEventPayload
  ): FlowGatewayConversationPreviewMessage[] {
    return Array.isArray(payload.conversation_preview?.messages)
      ? payload.conversation_preview.messages
      : [];
  }

  private renderGatewayPreviewMessage(
    message: FlowGatewayConversationPreviewMessage
  ) {
    const previewText = message.text
      ? stripBillingHeader(message.text)
      : message.redacted
        ? 'Content redacted by capture policy.'
        : 'No text content captured.';

    return html`
      <div class="conversation-preview-message">
        <div class="conversation-preview-header">
          <div class="conversation-preview-title">
            ${this.formatGatewayLabel(message.source)}
            ${this.formatGatewayLabel(message.role)}
          </div>
          <div class="gateway-badges">
            ${
              message.redacted
                ? html`<sl-badge pill variant="warning">Redacted</sl-badge>`
                : ''
            }
            ${
              message.truncated
                ? html`<sl-badge pill variant="warning">Truncated</sl-badge>`
                : ''
            }
            ${
              typeof message.original_length === 'number'
                ? html`
                    <sl-badge pill variant="neutral">
                      ${message.original_length.toLocaleString()} chars
                    </sl-badge>
                  `
                : ''
            }
          </div>
        </div>
        <pre class="conversation-preview-text">${previewText}</pre>
        ${
          message.truncated
            ? html`
                <div class="search-summary">
                  This stored preview was truncated before display.
                </div>
              `
            : ''
        }
      </div>
    `;
  }

  private renderGatewayConversationPreview(payload: FlowGatewayEventPayload) {
    const messages = this.getGatewayPreviewMessages(payload);
    const metadata = payload.conversation_preview?.metadata;
    if (messages.length === 0) {
      return html`
        <div class="payload-section-title">Conversation Preview</div>
        <div class="payload-block">
          <pre>No conversation preview captured for this event.</pre>
        </div>
      `;
    }

    return html`
      <div class="payload-section-title">Conversation Preview</div>
      <div
        class="gateway-badges"
        style="margin-bottom: var(--sl-spacing-small);"
      >
        <sl-badge pill>${messages.length} messages</sl-badge>
        ${
          metadata?.has_redacted_content
            ? html`<sl-badge pill variant="warning"
                >Contains redactions</sl-badge
              >`
            : ''
        }
        ${
          metadata?.has_truncated_content
            ? html`<sl-badge pill variant="warning"
                >Contains truncation</sl-badge
              >`
            : ''
        }
      </div>
      <div class="conversation-preview-list">
        ${messages.map((message) => this.renderGatewayPreviewMessage(message))}
      </div>
    `;
  }

  private renderGatewayEvent(event: FlowGatewayEvent) {
    const payload = this.gatewayPayload(event.payload);

    return html`
      <sl-details class="gateway-event">
        <div slot="summary" class="gateway-event-summary">
          ${this.renderGatewayField(
            'Time',
            this.formatDateTime(event.timestamp || null)
          )}
          ${this.renderGatewayField(
            'Model',
            payload.model_alias || payload.requested_model || 'Unknown model'
          )}
          ${this.renderGatewayField(
            'Provider',
            payload.provider_name ||
              payload.gateway_provider ||
              'Unknown provider'
          )}
          ${this.renderGatewayField(
            'Outcome',
            html`
              <sl-badge
                variant=${this.getGatewayOutcomeVariant(payload.outcome)}
              >
                ${this.formatGatewayLabel(gatewayOutcome(payload.outcome, payload))}
              </sl-badge>
            `
          )}
          ${this.renderGatewayField(
            'Cost',
            this.sessionCosts.figure(payload, this.detail?.session)
          )}
          ${this.renderGatewayField(
            'Tokens',
            this.formatGatewayTokens(payload.total_tokens)
          )}
        </div>

        <div class="gateway-event-meta">
          ${this.renderGatewayField(
            'HTTP',
            payload.status_code
              ? `${payload.method || 'POST'} ${payload.status_code}`
              : payload.method || 'n/a'
          )}
          ${this.renderGatewayField(
            'Endpoint',
            payload.endpoint_kind || payload.endpoint || 'n/a'
          )}
          ${this.renderGatewayField(
            'Prompt Tokens',
            this.formatGatewayTokens(payload.prompt_tokens)
          )}
          ${this.renderGatewayField(
            'Completion Tokens',
            this.formatGatewayTokens(payload.completion_tokens)
          )}
        </div>

        ${
          payload.error_detail
            ? html`
                <sl-alert
                  variant="danger"
                  open
                  style="margin-bottom: var(--sl-spacing-medium);"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  ${payload.error_detail}
                </sl-alert>
              `
            : ''
        }
        ${this.renderGatewayConversationPreview(payload)}
        <div class="payload-section-title">Event Payload</div>
        <div class="payload-block">
          <json-tree .data=${payload}></json-tree>
        </div>
      </sl-details>
    `;
  }

  private renderGatewayEventsPanel() {
    if (!this.detail) {
      return '';
    }

    const filteredEvents = this.getFilteredGatewayEvents();
    const query = this.gatewaySearchQuery.trim();

    return html`
      <sl-card>
        <div
          slot="header"
          class="session-item-title"
          style="display: flex; justify-content: space-between; gap: var(--sl-spacing-small); align-items: center;"
        >
          <span>Session Content</span>
          <sl-badge pill>
            ${
              query
                ? `${filteredEvents.length}/${this.gatewayEvents.length}`
                : this.gatewayEvents.length
            }
          </sl-badge>
        </div>
        <div class="gateway-events-panel">
          <div class="detail-meta">
            Normalized gateway events are rendered to show captured conversation
            previews and payload details.
          </div>
          <div class="interaction-toolbar">
            <sl-input
              label="Search captured session content"
              placeholder="Search previews, payloads, tool outputs, or errors"
              .value=${this.gatewaySearchQuery}
              @sl-input=${this.handleGatewaySearchQueryChange}
            ></sl-input>
          </div>
          <div class="search-summary">
            ${
              query
                ? `Showing ${filteredEvents.length} matching event${filteredEvents.length === 1 ? '' : 's'} for "${query}".`
                : `Showing all ${this.gatewayEvents.length} captured event${this.gatewayEvents.length === 1 ? '' : 's'}.`
            }
          </div>
          ${
            this.gatewayEventsError
              ? html`
                  <sl-alert variant="warning" open>
                    <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                    ${this.gatewayEventsError}
                  </sl-alert>
                `
              : ''
          }
          ${
            this.gatewayEventsLoading && this.gatewayEvents.length === 0
              ? html`
                  <div class="loading-state">
                    <sl-spinner></sl-spinner>
                    <div>Loading captured session content…</div>
                  </div>
                `
              : this.gatewayEvents.length === 0
                ? html`
                    <div class="empty-state">
                      <sl-icon name="diagram-3"></sl-icon>
                      <div>
                        No flow gateway events were recorded for this session.
                      </div>
                    </div>
                  `
                : filteredEvents.length === 0
                  ? html`
                      <div class="empty-state">
                        <sl-icon name="search"></sl-icon>
                        <div>
                          No captured session content matched "${query}".
                        </div>
                      </div>
                    `
                  : filteredEvents.map((event) =>
                      this.renderGatewayEvent(event)
                    )
          }
        </div>
      </sl-card>
    `;
  }

  private renderDetail() {
    if (this.detailLoading) {
      return html`
        <sl-card>
          <div class="loading-state">
            <sl-spinner></sl-spinner>
            <div>Loading session details…</div>
          </div>
        </sl-card>
      `;
    }

    if (!this.detail) {
      return html`
        <sl-card>
          <div class="empty-state">
            <sl-icon name="inbox"></sl-icon>
            <div>Select a session to inspect its activity.</div>
          </div>
        </sl-card>
      `;
    }

    const session = this.detail.session;

    return html`
      <div class="detail-stack">
        <sl-card>
          <div slot="header" class="session-item-title">
            <div
              style="display: flex; justify-content: space-between; gap: var(--sl-spacing-small); align-items: center; flex-wrap: wrap;"
            >
              <span>${this.getSessionDisplayName(session)}</span>
              <sl-badge variant=${this.getSessionVariant(session)}>
                ${this.getSessionLabel(session)}
              </sl-badge>
              <legal-hold-control
                resource-type="runtime_session"
                resource-id=${session.id}
                ?known-held=${session.legal_hold === true}
              ></legal-hold-control>
            </div>
          </div>
          <div class="detail-meta">
            ${this.getSourceLabel(session.session_source_type)} · Source ID
            <code>${session.session_source_id}</code>
          </div>
          ${
            session.session_reference
              ? html`
                  <div class="detail-meta">
                    Session reference <code>${session.session_reference}</code>
                  </div>
                `
              : ''
          }
          ${
            session.flow_execution_id
              ? html`
                  <div class="detail-meta">
                    Flow execution
                    <a
                      href=${consoleHref(`/console/flows/executions/${session.flow_execution_id}`)}
                      >${session.flow_execution_id}</a
                    >
                  </div>
                `
              : ''
          }
          <div
            style="display: flex; justify-content: flex-end; margin-top: var(--sl-spacing-medium);"
          >
            <sl-button
              variant="warning"
              ?disabled=${Boolean(session.ended_at)}
              ?loading=${this.actionLoading}
              @click=${() => this.endSelectedSession()}
            >
              ${session.ended_at ? 'Session ended' : 'End session'}
            </sl-button>
          </div>
          <div
            class="summary-grid"
            style="margin-top: var(--sl-spacing-medium);"
          >
            <div class="summary-card">
              <div class="summary-label">Requests</div>
              <div class="summary-value">
                ${this.formatNumber(session.total_requests)}
              </div>
              <div class="summary-detail">
                ${this.formatNumber(session.successful_requests)} succeeded,
                ${this.formatNumber(session.failed_requests)} failed
              </div>
            </div>
            <div class="summary-card">
              <div class="summary-label">Tokens</div>
              <div class="summary-value">
                ${this.formatNumber(session.token_usage.total_tokens)}
              </div>
              <div class="summary-detail">
                <token-figures
                  .usage=${session.token_usage}
                  expanded
                ></token-figures>
              </div>
            </div>
            <div class="summary-card">
              <div class="summary-label">Estimated spend</div>
              <div class="summary-value">
                ${this.sessionCosts.figure(session, this.costRefused ? WITHHELD_SESSION_COST : undefined)}
              </div>
              <div class="summary-detail">
                Last request ${this.formatDateTime(session.last_request_at)}
              </div>
            </div>
          </div>
        </sl-card>

        <sl-card>
          <div slot="header" class="session-item-title">Usage by model</div>
          ${this.renderModelBreakdown(this.detail.usage_by_model)}
        </sl-card>

        <sl-card style="--padding: 0;">
          <unified-session-history
            .sessions=${[this.detail.session]}
            hideSidebar
            style="height: 600px; display: block;"
          ></unified-session-history>
        </sl-card>
      </div>
    `;
  }

  render() {
    const collection = this.route.render();
    if (collection !== null) return collection;
    const filters = this.extraFilters;
    const selected =
      this.selectedSessionId &&
      (!this.isSearching || this.selectedSearchSessionVisible)
        ? (this.foundSessions?.items.find(
            (row) => row.id === this.selectedSessionId
          ) ??
          this.foundSessions?.related_sessions?.find(
            (row) => row.id === this.selectedSessionId
          ) ??
          this.observerSessions().find(
            (row) => row.id === this.selectedSessionId
          ) ??
          (this.investigationSession?.id === this.selectedSessionId
            ? this.investigationSession
            : undefined))
        : undefined;
    const supervision = selected?.supervision_state;
    return html`
      <div
        class="sessions-page ${this.selectedSessionId && (!this.isSearching || this.selectedSearchSessionVisible) ? 'has-detail' : ''}"
      >
        <view-header
          class="list-chrome"
          headerText="Sessions"
          description="Search agent activity or replay a session."
          width="extra-wide"
        >
          <div
            slot="main-column"
            class="session-actions"
            ?page-links=${isNewConsole()}
          >
            <sl-button
              size="small"
              href=${consoleHref('/console/worker-results')}
              >Worker results</sl-button
            >
            <sl-button
              size="small"
              href=${isNewConsole() ? '/console/sessions?view=continue' : '/console/sessions'}
              >${isNewConsole() ? 'Can continue' : 'Resume conversations'}</sl-button
            >
            <sl-button
              class="new-runner-session"
              size="small"
              variant="primary"
              @click=${() => void this.openNewSession()}
              >New session</sl-button
            >
          </div>
        </view-header>

        ${
          this.newSessionError
            ? html`<sl-alert
                class="new-session-error list-chrome"
                variant="warning"
                open
                closable
                @sl-after-hide=${() => (this.newSessionError = '')}
              >
                <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                ${this.newSessionError}
              </sl-alert>`
            : nothing
        }
        <new-runner-session-dialog
          .runners=${this.sessionRunners}
          ?open=${this.newSessionOpen}
          @runner-session-dialog-hide=${this.closeNewSession}
          @runner-session-started=${this.handleRunnerSessionStarted}
        ></new-runner-session-dialog>
        <div class="dashboard extra-wide">
          <div class="main-column">
            <div class="page">
              ${
                selected
                  ? html`<run-investigation
                      .session=${selected}
                      .hideCost=${this.costRefused}
                      @session-cost-withheld=${(event: CustomEvent<string>) => {
                        if (event.detail === this.selectedSessionId)
                          this.costRefused = true;
                      }}
                    ></run-investigation>`
                  : nothing
              }
              ${
                this.selectedSessionId &&
                (supervision ||
                  this.linkedWorkerSession === this.selectedSessionId ||
                  this.isSearching) &&
                (!this.isSearching || this.selectedSearchSessionVisible)
                  ? html`<worker-results-view
                      .sessionId=${this.selectedSessionId}
                      .spawnId=${this.spawnId}
                      .supervision=${supervision}
                    ></worker-results-view>`
                  : nothing
              }
              <list-toolbar
                class="list-chrome"
                searchPlaceholder="Search sessions"
                searchLabel="Search session content"
                .search=${this.searchQuery}
                .views=${[]}
                @search-change=${this.handleSearchChange}
              >
                <sl-select
                  size="small"
                  ?hidden=${!this.filtersOpen}
                  label="Source type"
                  value=${this.sessionSourceType}
                  @sl-change=${this.handleSessionSourceTypeChange}
                >
                  <sl-option value="all">All sources</sl-option>
                  ${this.sourceTypeOptions().map(
                    (kind) =>
                      html`<sl-option value=${kind}
                        >${this.sourceTypeLabel(kind)}</sl-option
                      >`
                  )}
                </sl-select>
                <sl-select
                  size="small"
                  ?hidden=${!this.filtersOpen}
                  label="Workspace"
                  value=${this.workspaceId}
                  ?disabled=${this.isSearching}
                  title="Filter sessions by terminal workspace"
                  @sl-change=${(event: Event) => {
                    this.workspaceId = (
                      event.target as HTMLSelectElement
                    ).value;
                    void this.applyFilters();
                  }}
                >
                  <sl-option value="">All workspaces</sl-option>
                  ${Array.from(new Map([...this.seenWorkspaces, ...(this.workspaceId && !this.seenWorkspaces.has(this.workspaceId) ? [[this.workspaceId, this.workspaceId] as [string, string]] : [])])).map(([id, label]) => html`<sl-option value=${id}>${label}</sl-option>`)}
                </sl-select>
                <sl-select
                  size="small"
                  ?hidden=${!this.filtersOpen}
                  label="Status"
                  value=${this.status}
                  @sl-change=${this.handleStatusChange}
                >
                  <sl-option value="all">All</sl-option>
                  <sl-option value="active">Open</sl-option>
                  <sl-option value="ended">Ended</sl-option>
                </sl-select>
                <sl-select
                  size="small"
                  label="Date range"
                  value=${this.selectedRange}
                  @sl-change=${this.handleRangeChange}
                >
                  <sl-option value="last-7">Last 7 days</sl-option>
                  <sl-option value="last-30">Last 30 days</sl-option>
                  <sl-option value="last-90">Last 90 days</sl-option>
                  <sl-option value="all">All time</sl-option>
                  <sl-option value="custom">Custom</sl-option>
                </sl-select>
                ${
                  this.selectedRange === 'custom'
                    ? html`
                        <sl-input
                          type="date"
                          label="Start date"
                          .value=${this.startDate}
                          @sl-change=${this.handleStartDateChange}
                        ></sl-input>
                        <sl-input
                          type="date"
                          label="End date"
                          .value=${this.endDate}
                          @sl-change=${this.handleEndDateChange}
                        ></sl-input>
                      `
                    : nothing
                }
                <sl-select
                  size="small"
                  ?hidden=${!this.filtersOpen}
                  label="Has artifacts"
                  data-testid="has-artifacts-filter"
                  value=${this.hasArtifacts}
                  @sl-change=${this.handleHasArtifactsChange}
                >
                  <sl-option value="all">Any session</sl-option>
                  <sl-option value="any">Any artifact</sl-option>
                  <sl-option value="transcript">Transcript</sl-option>
                  <sl-option value="screenshot">Screenshot</sl-option>
                  <sl-option value="document">Document</sl-option>
                  <sl-option value="audio">Audio</sl-option>
                </sl-select>
                <sl-select
                  size="small"
                  ?hidden=${!this.filtersOpen}
                  label="Sort"
                  .value=${this.sort}
                  ?disabled=${this.isSearching}
                  title=${this.isSearching ? 'Search results are ordered by relevance' : 'Descending order across all matching sessions'}
                  @sl-change=${(event: Event) => {
                    const value = (event.target as HTMLSelectElement)
                      .value as typeof this.sort;
                    if (value === this.sort) return;
                    this.sort = value;
                    this.syncUrl();
                    void this.loadSessions();
                  }}
                >
                  <sl-option value="last_activity">Last activity</sl-option>
                  <sl-option value="started">Started</sl-option>
                  <sl-option value="cost">Cost</sl-option>
                  <sl-option value="requests">Requests</sl-option>
                </sl-select>
                <sl-button
                  size="small"
                  data-testid="toggle-filters"
                  aria-expanded=${String(this.filtersOpen)}
                  @click=${() => {
                    this.filtersOpen = !this.filtersOpen;
                  }}
                  >Filters${filters.length ? ' (' + filters.length + ')' : ''}</sl-button
                >
                <span
                  slot="actions"
                  class="filter-actions"
                  ?hidden=${!this.hasActiveFilters()}
                >
                  <sl-button
                    size="small"
                    variant="default"
                    @click=${this.clearFilters}
                    >Clear filters</sl-button
                  >
                </span>
                <span slot="count" class="session-count"
                  >${this.sessionCountLabel}</span
                >
              </list-toolbar>
              <div
                class="list-chrome search-options"
                ?hidden=${!this.filtersOpen && !this.embeddingSettingsOpen && filters.length === 0}
              >
                ${filters.map(
                  ({ label, clear }) =>
                    html`<button
                      type="button"
                      class="filter-chip"
                      aria-label=${`Remove ${label}`}
                      @click=${() => {
                        clear();
                        void this.applyFilters();
                      }}
                    >
                      <span>${label}</span><span aria-hidden="true">×</span>
                    </button>`
                )}
                ${this.renderEmbeddingSettings()}
              </div>
              ${
                this.isPremium
                  ? nothing
                  : html`
                      <button
                        type="button"
                        class="titles-upsell-hint list-chrome"
                        @click=${this.openTitlesUpgrade}
                      >
                        Unlock AI titles for these sessions
                      </button>
                    `
              }
              ${this.sessionSourceType === 'flow_execution' ? html`<flow-conversation-list class="list-chrome"></flow-conversation-list>` : nothing}
              ${
                this.error && this.sessions
                  ? html`
                      <sl-alert class="list-chrome" variant="danger" open>
                        <sl-icon
                          slot="icon"
                          name="exclamation-triangle"
                        ></sl-icon>
                        ${this.error}
                      </sl-alert>
                    `
                  : ''
              }
              ${
                this.error &&
                !this.sessions &&
                !this.isSearching &&
                !this.selectedSessionId
                  ? this.renderLoadError()
                  : this.isSearching
                    ? html`
                        <div class="search-layout">
                          <section
                            class="search-list"
                            aria-label="Search results"
                          >
                            ${this.renderShareSearch()}
                            ${this.renderSearchNotices()}
                            ${this.renderSearchResults()}
                          </section>
                          ${
                            this.selectedSearchSessionVisible
                              ? this.renderObserver(this.readerSessions())
                              : ''
                          }
                        </div>
                      `
                    : this.loading
                      ? this.renderListPreview()
                      : html` ${this.renderObserver(this.observerSessions())} `
              }
            </div>
          </div>
        </div>
      </div>
    `;
  }
}
