import { disclose } from '../../console-motion';
import { pinControl, readPinOptions } from '../../components/pin-view';
import { hasPermission } from '../../permissions';
import {
  hasCurrentConsoleLogin,
  matchesConsoleReader,
} from '../../console-session';
import { shortName } from '../../components/console-windowed-list';
import { pressConsoleLink } from '../../console-transition';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  GROUPING_KEY,
  LARGE_FLOW_ACCOUNT,
  addressFilters,
  addressGrouping,
  filterAddress,
  readGrouping,
  savedGrouping,
  PagedFlows,
  applyRun,
  rangeStartDate,
  runEvent,
  withholdFlowUsage,
  type FlowQuery,
  type RunEvent,
} from './paged-flows';
import {
  ActivityRefresh,
  PASSIVE_FLOOR_MS,
} from '../../utils/activity-refresh';
import './flow-windowed-list';
import '../../components/console-route-skeleton';
import { pendingCell } from '../../components/pending-cell';
import {
  FLOW_GROUP_RESOURCES,
  FLOW_GROUPINGS,
  selectedFlowReview,
} from './grouped-flows';
import './grouped-flows';
import type {
  FlowFilters as GroupedFlowFilters,
  FlowGroupBy,
  FlowItem,
  WorkAction,
} from '../../run-groups-api';
import type { ConsoleCount } from '../../console-paging';
import type { WorkSelectionDialog } from '../../components/work-selection';
import '../../components/work-selection';
import { renderHeaderColumnPicker, renderListHeaders } from '../../table';
import {
  flowListSession,
  flowsRoute,
  resolvedFlowListSession,
  type FlowListSession,
} from './flows-route';
import type { FormRequest } from '../../services/console-form';
import { consoleHref } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
import {
  FLOW_SNAPSHOT_PREFIX,
  LEGACY_FLOW_SNAPSHOT_PREFIX,
  getConsoleSnapshotScope,
  readMigratedSnapshot,
  removeConsoleSnapshot,
  removeFlowSnapshots,
  writeConsoleSnapshot,
  type ConsoleSnapshotScope,
} from '../../utils/console-snapshot';
import { ConsoleStatus } from '../../controllers/console-status';
import { NearEnd } from '../../controllers/near-end';
import { WindowedRows } from '../../controllers/windowed-rows';
import {
  flowGroups,
  type CursorList,
  type FlowGroup,
} from '../../run-groups-api';
import { tableScrollStyles } from '../../styles/table-scroll';
import { flowAmount, flowPrice } from './flow-price';
import {
  LitElement,
  html,
  css,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { replaceListFilters } from '../../utils/list-filter-url';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { ListTable, dataTableStyles, listTableStyles } from '../../table';
import type { ListColumn } from '../../table';
import '../../table/data-table';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/divider/divider.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '../../components/list-toolbar.ts';
import '../../components/resource-actions.ts';
import '../../components/list-selection.ts';
import '../../components/time-range-select.ts';
import { totalTokensOf } from '../../components/token-figures';
import { router } from '../../router';
import { Router } from '../../router';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import {
  ApiError,
  currentUserProfile,
  getUserProfile,
  hasConsoleIdentity,
  onUserProfileRead,
  type UserProfile,
  FLOW_COST_REFUSED,
  FLOW_SUMMARY_PAGE_SIZE,
  getFlowChoices,
  getFlowSummaryPage,
  onApiCachesInvalidated,
  type FlowListFilters,
  type FlowSummary,
  getFlowPresetSummaries,
  getFlowExecutions,
  getTrackers,
  deleteFlow,
  sendCommandToExecution,
  triggerFlowExecution,
  updateFlow,
} from '../../api';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import type { ResourceAction } from '../../components/resource-actions.ts';
import { actionsFor, intersectActions } from '../../actions';
import { confirmStopExecution } from '../../actions/flow-execution-actions';
import {
  flowDetailUrl,
  manualStartAllowed,
  FLOW_BULK_ACTION_IDS,
  type FlowActionResource,
} from '../../actions/flow-actions';
import {
  ListSelectionController,
  confirmBulkAction,
  type BulkAction,
} from '../../components/list-selection';
import {
  formatLocalDateTime,
  formatRelativeTime,
  parseUTCDate,
} from '../../utils/date';
import {
  IN_FLIGHT_EXECUTION_STATUSES,
  RUNNING_STATUSES,
  executionDurationText,
} from '../../utils/execution';
// Re-exported below: the list and the flow detail page state the trigger the
// same way, so the reading lives in one module.
import { flowTriggerSummary } from '../../utils/flow-trigger';
import {
  executionStatusLabel,
  executionStatusVariant,
} from '../../utils/execution-presentation';
import {
  executionSubjectCss,
  renderExecutionSubject,
  type ExecutionSubjectSource,
} from '../../utils/execution-subject';
import consoleStyles from '../../styles/console-styles.css?inline';
import type { Flow, GatewayTokenUsage } from '../../types';
import { consoleDialogStyles } from '../../styles/console-dialog';
import {
  effectiveViewMode,
  loadViewMode,
  saveViewMode,
  subscribeNarrowViewport,
  type ListViewMode,
  type NarrowViewportSubscription,
} from '../../utils/view-mode';
import '../../components/view-header';
import { pageTitle } from '../../utils/page-title';

export { flowTriggerSummary };

/**
 * A quiet marker for a flow whose own model cannot serve a run: deleted out
 * from under it, or its key rejected. Nothing for a healthy or unset model.
 */
export function modelHealthMarker(flow: Flow) {
  const health = flow.model_health;
  if (!health || health.status === 'ok') return nothing;
  const missing = health.status === 'missing';
  const label = missing ? 'Model deleted' : 'Model key failing';
  const title = missing
    ? 'The model this flow used was deleted. Choose another model.'
    : `The model's credential failed${health.code ? ` (${health.code})` : ''}. Runs will fail until the key is replaced.`;
  return html`<sl-badge
    class="model-health"
    variant="warning"
    pill
    title=${title}
    data-testid="flow-model-health"
    >${label}</sl-badge
  >`;
}

/** A flow row from the list endpoints, where id and name are always present. */
export type FlowListItem = Flow & { id: string; name: string };

/** Normalize nullable summary metadata to the existing presentation shape. */
function flowSummaryRow(summary: FlowSummary): FlowListItem {
  const account = currentUserProfile()?.account_id;
  return {
    ...summary,
    revision: summary.revision ?? undefined,
    execution_stats:
      account && summary.account_id && summary.account_id !== account
        ? null
        : summary.execution_stats,
    description: summary.description ?? undefined,
    icon: summary.icon ?? undefined,
    account_id: summary.account_id ?? undefined,
    trigger_event_source: summary.trigger_event_source ?? undefined,
    trigger_event_types: summary.trigger_event_types ?? undefined,
    ai_model_id: summary.ai_model_id ?? undefined,
  };
}

const FLOW_SNAPSHOT_LIMIT = 30;

interface FlowSnapshot {
  rows: FlowListItem[];
  total: number;
}

function countFlows(count: number): string {
  return `${count} ${count === 1 ? 'flow' : 'flows'}`;
}

/** How many flows the classic list reads at a time as its reader scrolls. */
const FLOW_PAGE_SIZE = 50;

/** The server's answer to one list query, as far as it was read. */
interface FlowRows {
  flows: FlowSummary[];
  /** Flows that match the filters, loaded or not. */
  matched: number;
  /** Flows in the account, if a filtered read could tell. */
  account: number | null;
  /** The query these rows answer. */
  query: string;
  filters: string;
  /** Start of the window their statistics cover, the same on every page. */
  since: string;
}

function savedFlowList(snapshot: FlowSnapshot): FlowSnapshot | null {
  if (
    !Array.isArray(snapshot.rows) ||
    !snapshot.rows.length ||
    !snapshot.rows.every(
      (row) => typeof row?.id === 'string' && typeof row.name === 'string'
    ) ||
    !Number.isSafeInteger(snapshot.total) ||
    snapshot.total < snapshot.rows.length
  )
    return null;
  return { rows: flowSnapshot(snapshot.rows), total: snapshot.total };
}

/** Never replay spend or volumes from storage, even from an older snapshot. */
function flowSnapshot(flows: FlowListItem[]): FlowListItem[] {
  return flows.slice(0, FLOW_SNAPSHOT_LIMIT).map((flow) => {
    const stats = flow.execution_stats;
    const run = serverLastRun(stats);
    return {
      id: flow.id,
      name: flow.name,
      description: flow.description,
      icon: flow.icon,
      is_enabled: flow.is_enabled,
      ci_only: flow.ci_only,
      agent_type: flow.agent_type,
      revision: flow.revision,
      model_health: flow.model_health,
      source_preset_id: flow.source_preset_id,
      trigger_event_source: flow.trigger_event_source,
      trigger_event_types: flow.trigger_event_types,
      schedule_state: flow.schedule_state,
      execution_stats: stats
        ? {
            since: stats.since,
            runs: stats.runs,
            failed: stats.failed,
            total_execs: stats.total_execs,
            last_run_at: stats.last_run_at,
            last_run: run && {
              id: run.id,
              status: run.status,
              start_time: run.start_time,
              end_time: run.end_time,
            },
          }
        : stats,
    };
  });
}

export interface FlowExecution extends ExecutionSubjectSource {
  id: string;
  flow_id: string;
  flow_name?: string | null;
  status: string;
  start_time: string;
  end_time?: string;
}

function runReadFallback(
  error: unknown,
  previous: FlowExecution[]
): FlowExecution[] {
  return error instanceof ApiError && [401, 403, 404].includes(error.status)
    ? []
    : previous;
}

/**
 * The last run `flows/summary` states for a flow, as a list row's run.
 *
 * The list no longer reads a sample of recent executions (#1695), so the Last
 * run cell's status chip and run link come from the summary's `last_run`.
 * Returns null when the server sent none (the flow never ran, or an older
 * server), and the cell falls back to "Ran <when>" from `last_run_at`.
 */
export function serverLastRun(
  stats: Record<string, any> | null | undefined
): FlowExecution | null {
  const last = stats?.last_run;
  if (!last || typeof last.id !== 'string' || !last.start_time) {
    return null;
  }
  return {
    id: last.id,
    flow_id: '',
    status: String(last.status || ''),
    start_time: String(last.start_time),
    end_time: last.end_time || undefined,
    trigger_subject: last.trigger_subject ?? null,
    trigger_subject_url: last.trigger_subject_url ?? null,
    trigger_subject_ci: last.trigger_subject_ci ?? null,
    trigger_subject_ci_url: last.trigger_subject_ci_url ?? null,
  };
}

export type FlowsViewMode = 'list' | 'cards';

const VIEW_MODE_KEY = 'preloop.flows.view_mode';

/**
 * How many recent runs the page reads to build the in-range counts.
 *
 * There is no date filter on the executions list, so the range is applied in
 * the browser over the newest N runs. Every count derived from it carries the
 * window in its `title` when the window is full, because a number that is a
 * sample of a wider period has to say so (DESIGN.md, The Inventory box).
 */
const EXECUTIONS_SAMPLE_LIMIT = 200;

/**
 * Thin wrapper around `loadViewMode` so flows-view.test.ts can assert the
 * default/cast directly. Also used to initialise and restore the page view.
 */
export function loadInitialFlowsViewMode(): FlowsViewMode {
  return loadViewMode(VIEW_MODE_KEY) as FlowsViewMode;
}

export type FlowRange = 'day' | 'week' | 'month' | 'year';

/**
 * What a flow is doing, in one word.
 *
 * - `paused`: the operator turned it off, or its schedule is suspended. It
 *   exists and will not fire.
 * - `draft`: enabled, but nothing can start it - no trigger source and no
 *   run behind it. It was created and never wired up.
 * - `enabled`: everything else.
 */
export type FlowStatus = 'enabled' | 'paused' | 'draft' | 'retired';

export type FlowStatusFilter = FlowStatus | 'failing' | 'scheduled';

/** One normalised table (and card) row. */
export interface FlowListRow {
  id: string;
  name: string;
  /** The preset the flow was cloned from, or 'Custom flow'. */
  presetLabel: string;
  /** Stable filter value: the source preset id, or 'custom'. */
  presetValue: string;
  icon: string;
  description: string;
  detailUrl: string;
  triggerLabel: string;
  triggerTitle: string;
  status: FlowStatus;
  statusLabel: string;
  lastRun: FlowExecution | null;
  /**
   * When the most recent run is older than the executions sample, the server
   * still knows when it was; the cell says so rather than "No run".
   */
  lastRunAt: string | null;
  runs: number | null;
  failed: number | null;
  /**
   * Tokens over the same window as `cost`, or null when the server measured
   * no window or no run fell in it. Null means unknown, not zero.
   */
  tokenUsage: GatewayTokenUsage | null;
  cost: number | null;
  unpricedRequests?: number | null;
  /** True when runs, failed and cost all come from the server's window. */
  countsFromServer: boolean;
  source: FlowListItem;
}

/** The little the action registry needs to know about a flow row. */
function flowActionResource(row: FlowListRow): FlowActionResource {
  return {
    id: row.id,
    name: row.name,
    agent_type: row.source?.agent_type,
    trigger_event_source: row.source?.trigger_event_source,
    is_enabled: row.status !== 'paused' && row.status !== 'retired',
    retired_at: row.source?.retired_at ?? null,
    ci_only:
      row.source?.ci_only === true ||
      row.source?.git_clone_config?.publication_mode === 'read_only',
  };
}

const FLOW_STATUS_LABELS: Record<FlowStatus, string> = {
  enabled: 'Enabled',
  paused: 'Paused',
  draft: 'Draft',
  retired: 'Retired',
};

/** Soft chips only: a paused flow is a state, not an outcome (DESIGN.md). */
const FLOW_STATUS_VARIANTS: Record<FlowStatus, 'success' | 'neutral'> = {
  enabled: 'success',
  paused: 'neutral',
  draft: 'neutral',
  retired: 'neutral',
};

export function flowStatusOf(flow: Flow): FlowStatus {
  if (flow.retired_at) return 'retired';
  if (flow.is_enabled === false) return 'paused';
  if (
    flow.trigger_event_source === 'schedule' &&
    flow.schedule_state &&
    !flow.schedule_state.active
  ) {
    return 'paused';
  }
  const hasRun = Number(flow.execution_stats?.total_execs || 0) > 0;
  if (!flow.trigger_event_source && !hasRun && flow.execution_stats !== null)
    return 'draft';
  return 'enabled';
}

/**
 * A backend timestamp as epoch milliseconds.
 *
 * `Date.parse` reads a naive `2026-09-03T09:00:00` as local time, while the
 * range boundary this is compared against is UTC. West of Greenwich that
 * shifted every run count, the failures filter and the last-run sort by the
 * offset; `parseUTCDate` is what the rest of the console uses for the same
 * reason.
 */
function timeValue(value: string | null | undefined): number {
  if (!value) return Number.NEGATIVE_INFINITY;
  const parsed = parseUTCDate(value).getTime();
  return Number.isNaN(parsed) ? Number.NEGATIVE_INFINITY : parsed;
}

export interface FlowFilterState {
  query: string;
  /** Source preset ids and/or 'custom'. Empty means every kind. */
  presets: string[];
  /** Empty means every status. */
  statuses: FlowStatusFilter[];
}

export const EMPTY_FLOW_FILTERS: FlowFilterState = {
  query: '',
  presets: [],
  statuses: [],
};

/** Page tools that live in the More menu rather than in the header row. */
const PAGE_MORE: readonly string[] = ['Runs', 'Flow settings'];

/** Pause, Resume and Retire, as in the grouped bar; Delete stays last. */
const FLAT_LIFECYCLE: readonly ResourceAction[] = [
  { id: 'pause', label: 'Pause', icon: 'pause-circle', variant: 'default' },
  { id: 'resume', label: 'Resume', icon: 'play-circle', variant: 'success' },
  { id: 'retire', label: 'Retire', icon: 'archive', variant: 'default' },
];

@customElement('flows-view')
export class FlowsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  /** Multi-select for the flow table and the card grid. */
  readonly selection = new ListSelectionController<FlowListRow>(this, {
    idOf: (row) => row.id,
    total: () => (this.paged || this.showingFlowSnapshot ? 0 : this.matched),
    loadAll: () => this.readSelection(),
  });

  static styles = [
    tableScrollStyles,
    [
      consoleDialogStyles,
      unsafeCSS(consoleStyles),
      listTableStyles,
      dataTableStyles,
      unsafeCSS(executionSubjectCss),
      css`
        sl-button.pending {
          opacity: 0.7;
        }
        :host {
          display: block;
        }

        .flow-tools {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          flex: 1 1 36rem;
          min-width: 0;
        }
        .flow-tools[hidden] {
          display: none;
        }
        .flow-tools > list-toolbar {
          flex: 1 1 0;
          min-width: min(100%, 53rem);
        }
        .page-actions sl-button.pending::part(base) {
          background: var(--console-hover-tint);
        }
        /* Pin view and More end the row of filters, or start the next one
           where a narrow page has no room for them. */
        .page-links {
          display: flex;
          align-items: center;
          justify-content: flex-end;
          gap: var(--sl-spacing-x-small);
          flex: 0 0 auto;
          /* Pin view arrives late. Its place is kept, so the row never breaks
             after it was drawn. */
          min-width: min(100%, 10.25rem);
          margin-inline-start: auto;
          min-height: var(--hit);
        }
        /* The first page may arrive before the independent count chooses
           grouping. Leave room for the flat List/Cards switch in either mode. */
        .paged list-toolbar::part(views) {
          min-width: 9.85rem;
          min-height: var(--hit);
        }
        /* The selection bar takes the toolbar over, as for the filters. */
        .paged:has(console-flow-groups[selecting]) .page-links,
        .page-links[hidden],
        .flow-tools[data-folded]
          :is(.page-links > :not(.group-note), .flow-sort) {
          display: none;
        }
        .group-note {
          margin-inline-end: auto;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .page-actions,
        .extra-filters,
        .flow-sort {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          flex-wrap: wrap;
        }
        .extra-filters,
        .flow-sort {
          flex: 1 1 100%;
        }
        .flow-sort {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .flow-sort select {
          font: inherit;
          color: var(--console-body-color);
          background: var(--console-button-face);
          border: 1px solid var(--console-button-border);
          border-radius: var(--sl-border-radius-medium);
          height: 32px;
        }
        .flow-tools sl-select::part(tags) {
          min-width: 0;
        }
        .flow-tools sl-select::part(tag) {
          max-width: 100%;
        }
        .flow-tools sl-select {
          width: 9rem;
          max-width: 100%;
        }
        /* Share the row with search and the reserved view switcher. */
        .flow-tools list-toolbar sl-select {
          width: 8rem;
        }
        .paged::part(count) {
          min-width: 6rem;
        }
        .flow-tools time-range-select {
          width: 5rem;
        }
        .preset-dialog {
          --width: 58rem;
        }
        .flow-detail dl {
          display: grid;
          grid-template-columns: auto minmax(0, 1fr);
          gap: var(--sl-spacing-medium);
        }
        .flow-detail dd {
          margin: 0;
        }
        .flow-detail,
        .preset-dialog {
          overflow-wrap: anywhere;
        }
        .preset-dialog .flow-description {
          height: auto;
          overflow: visible;
        }
        .preset-dialog .flow-title {
          white-space: normal;
        }
        .preset-dialog .flow-header {
          flex-wrap: wrap;
        }
        /* The count stays with the first row when the links need a second. */
        .paged::part(count) {
          align-self: flex-start;
          line-height: var(--hit);
        }
        @media (max-width: 767px) {
          .paged::part(toolbar) {
            position: relative;
          }
          .paged::part(count) {
            position: absolute;
            right: 0;
            min-width: 0;
          }
          .paged[flat]::part(count) {
            bottom: var(--sl-spacing-small);
          }
          /* Only the table has a sort row. Reserve the count on the first
             row for groups while letting the page links use the full width. */
          .paged:not([flat])::part(count) {
            top: 0;
            min-width: 10ch;
          }
          .paged list-toolbar:not([selecting]) {
            flex: 0 0 auto;
            min-width: 0;
            width: calc(100% - 7rem);
          }
          .paged list-toolbar::part(views) {
            min-width: 0;
          }
          .page-links {
            flex-wrap: wrap;
          }
          .group-note {
            flex: 1 1 100%;
            order: 1;
          }
          .page-actions {
            gap: var(--sl-spacing-x-small);
          }
          .page-actions sl-button::part(label) {
            padding-inline: var(--sl-spacing-small);
          }
        }
        @media (max-width: 767px), (pointer: coarse) {
          .paged,
          .preset-dialog,
          .flow-detail {
            --sl-input-height-small: 44px;
          }
          .flow-sort select {
            height: 44px;
          }
        }
        @media (max-width: 767px) {
          .preset-dialog::part(panel),
          .flow-detail::part(panel) {
            height: 100dvh;
            width: 100vw;
            max-width: none;
            max-height: none;
            border-radius: 0;
          }
        }

        /* --- List view --- */
        /* Fixed layout so the columns come from the colgroup and not from the
         longest flow name: a flow named after a repository path used to push
         the kebab past the right edge of the card. */
        .flows-table {
          table-layout: fixed;
          width: 100%;
          min-width: 1120px;
        }
        .table-scroll {
          overflow-x: auto;
          width: 100%;
        }
        .flows-table th,
        .flows-table td {
          padding: var(--sl-spacing-small);
          vertical-align: middle;
          min-width: 0;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .flows-table th {
          padding: 0;
        }
        /* Same measurement as the agents table: one medium sl-button is 48px
         wide, so the column is 56px of content plus 8px of padding a side.
         Anything narrower clips the kebab off its left edge. */
        .flows-table th.actions-cell,
        .flows-table td.actions-cell {
          width: 72px;
          text-align: right;
          padding-left: var(--sl-spacing-x-small);
          padding-right: var(--sl-spacing-x-small);
          overflow: visible;
        }
        .actions-cell resource-actions::part(container) {
          overflow: visible;
        }
        /* The two columns that carry words get the room; the counters are
         sized to their widest plausible number and nothing more. A flow
         called "Release Sentinel db-migration" must be readable without a
         tooltip, which is what the first screenshot round got wrong. */
        /* The fixed columns and the percentages used to add up to more than
         the 1125px table at 1440, so the browser scaled the percentages down
         and the name and the last run were cut to "Pull request review..."
         and "exa..." (U-09). The counters now take what a compact value needs
         and the two word columns share the rest; Trigger is the one that
         gives way. */
        .col-flow {
          width: 26%;
        }
        .col-trigger {
          width: 10%;
        }
        .col-status {
          width: 96px;
        }
        .col-last-run {
          width: 26%;
        }
        .col-runs,
        .col-failed {
          width: 64px;
        }
        /* One compact total ("12.4M"). The in/out/cache breakdown is in the
         tooltip and on the flow's own page. */
        .col-tokens {
          width: 72px;
        }
        .col-cost {
          width: 80px;
        }
        /* First and last columns keep the card's own gutter. */
        .flows-table th:first-child .sort-button,
        .flows-table td:first-child {
          padding-left: var(--sl-spacing-medium);
        }
        .flow-row {
          cursor: pointer;
        }
        .flow-row:hover td {
          background: var(--console-hover-tint);
        }
        .flow-identity {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-small);
          min-width: 0;
        }
        .flow-identity sl-icon {
          color: var(--sl-color-neutral-700);
          flex-shrink: 0;
          font-size: 18px;
        }
        .flow-identity-text {
          min-width: 0;
          overflow: hidden;
        }
        /* Names never wrap: one two-line name makes the whole table ragged. */
        .row-link {
          color: var(--console-link-color);
          display: block;
          font-weight: var(--sl-font-weight-semibold);
          overflow: hidden;
          text-decoration: none;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .row-link:hover,
        .row-link:focus-visible {
          text-decoration: underline;
        }
        .group-filter {
          min-width: 11.5rem;
        }
        /* The filter selects are named for a screen reader; the toolbar has
         no room to print the label. */
        .preset-filter::part(form-control-label),
        .status-filter::part(form-control-label),
        .group-filter::part(form-control-label) {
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
        .row-subtitle {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .muted-cell {
          color: var(--console-meta-color);
        }
        /* Counters read as a column of digits, so they need less air than a
         sentence does; the width they give back goes to the names. */
        .flows-table td.numeric,
        .flows-table th.numeric,
        .flows-table th.numeric .sort-button {
          text-align: right;
          font-variant-numeric: tabular-nums;
          white-space: nowrap;
          padding-left: var(--sl-spacing-x-small);
          padding-right: var(--sl-spacing-x-small);
        }
        .last-run {
          display: flex;
          flex-direction: column;
          gap: 2px;
          min-width: 0;
        }
        .last-run-line {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          min-width: 0;
        }
        .last-run-line .status-chip {
          flex-shrink: 0;
        }
        .last-run .meta {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          white-space: nowrap;
        }
        .row-actions {
          display: flex;
          justify-content: flex-end;
        }
        .visually-hidden {
          position: absolute;
          width: 1px;
          height: 1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
        }

        /* --- Cards view --- */
        /* auto-fill, not auto-fit: two flows stay two 320px cards rather than
         stretching into two half-screen banners. */
        .flows-grid,
        .presets-grid {
          display: grid;
          grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
          gap: var(--sl-spacing-large);
          margin-bottom: var(--sl-spacing-large);
        }
        .flows-grid > sl-card,
        .presets-grid > sl-card {
          width: 100%;
          min-width: 0;
          box-sizing: border-box;
        }
        .load-more {
          display: flex;
          align-items: center;
          justify-content: center;
          gap: var(--sl-spacing-x-small);
          box-sizing: content-box;
          min-height: var(--sl-input-height-small);
          padding: var(--sl-spacing-medium) 0;
          color: var(--sl-color-neutral-600);
          font-size: var(--sl-font-size-small);
        }
        .flow-card {
          cursor: pointer;
          height: 100%;
        }
        .flow-card::part(base) {
          height: 100%;
          display: flex;
          flex-direction: column;
        }
        .flow-card::part(body) {
          flex: 1;
          display: flex;
          flex-direction: column;
        }
        .flow-header {
          display: flex;
          justify-content: space-between;
          align-items: center;
          gap: var(--sl-spacing-small);
          min-width: 0;
        }
        .flow-title {
          display: flex;
          align-items: center;
          gap: 8px;
          font-size: var(--console-text-card-title);
          font-weight: 600;
          min-width: 0;
        }
        .flow-title a {
          color: inherit;
          text-decoration: none;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }
        .flow-title a:hover,
        .flow-title a:focus-visible {
          text-decoration: underline;
        }
        .card-actions {
          flex-shrink: 0;
        }
        /* A fixed height keeps the meta rows and footers of a row of cards on
         the same line. 5.75rem was cut for a three-line clamp; the clamp is
         two lines plus the toggle, so the rest was a dead band under every
         description. */
        .flow-description {
          color: var(--console-meta-color);
          margin-bottom: 12px;
          font-size: var(--console-text-meta);
          height: 4rem;
          overflow: hidden;
        }
        .flow-description-text {
          display: -webkit-box;
          -webkit-line-clamp: 2;
          -webkit-box-orient: vertical;
          overflow: hidden;
          line-height: 1.35;
        }
        .flow-description-placeholder {
          color: var(--console-meta-color);
          font-style: italic;
        }
        .flow-description-action {
          margin-top: var(--sl-spacing-2x-small);
        }
        .card-meta {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
          margin-top: 12px;
          padding-top: 12px;
          border-top: 1px solid var(--console-hairline);
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
        }
        .card-meta .stat-item {
          display: flex;
          align-items: center;
          gap: 4px;
          min-width: 0;
        }
        .flow-footer {
          display: flex;
          gap: 8px;
          justify-content: space-between;
          align-items: center;
        }
        .flow-footer-actions {
          display: flex;
          gap: 8px;
        }
        /* The footer's left half: outcome, subject, when, on one line that
         truncates rather than pushing the buttons off the card. */
        .card-last-run {
          align-items: center;
          color: inherit;
          display: flex;
          gap: var(--sl-spacing-x-small);
          min-width: 0;
          overflow: hidden;
          text-decoration: none;
          white-space: nowrap;
        }
        .card-last-run .status-chip {
          flex-shrink: 0;
        }
        .card-last-run .meta {
          color: var(--console-meta-color);
          flex-shrink: 0;
          font-size: var(--console-text-meta);
        }

        /* --- Page furniture --- */
        .active-executions {
          margin-bottom: var(--sl-spacing-large);
        }
        .executions-list {
          display: flex;
          flex-direction: column;
          gap: 8px;
          margin-top: 12px;
        }
        .execution-item {
          display: flex;
          justify-content: space-between;
          align-items: center;
          padding: 12px;
          border-bottom: 1px solid var(--console-hairline);
          cursor: pointer;
        }
        .execution-item:hover {
          background: var(--console-hover-tint);
        }
        .execution-item-actions {
          display: flex;
          align-items: center;
          gap: 4px;
          flex-shrink: 0;
        }
        .execution-info {
          display: flex;
          align-items: center;
          gap: 12px;
          flex: 1;
          min-width: 0;
        }
        .header-actions {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-small);
        }

        @media (max-width: 767px), (pointer: coarse) {
          .header-actions:has(sl-dropdown) sl-button::part(base),
          .header-actions sl-menu-item::part(base) {
            min-height: 44px;
            min-width: 44px;
          }
        }

        .section-header {
          display: flex;
          justify-content: space-between;
          align-items: center;
          margin: 24px 0 16px 0;
        }
        .section-header h2 {
          font-size: var(--console-text-card-title);
          font-weight: 600;
          margin: 0;
        }
        .presets-collapsed {
          text-align: center;
          padding: 24px 16px;
          color: var(--console-meta-color);
          font-size: var(--console-text-body);
        }
        .empty-state-wrapper {
          box-sizing: border-box;
          display: flex;
          justify-content: center;
          width: 100%;
          margin-top: var(--sl-spacing-large);
          margin-bottom: var(--sl-spacing-large);
        }
        .empty-card {
          width: 100%;
          max-width: 580px;
        }
        .empty-card::part(base) {
          border: 1px solid
            color-mix(in srgb, var(--sl-color-primary-600) 35%, transparent);
          box-shadow: var(--sl-shadow-large);
          border-radius: var(--sl-border-radius-large);
          overflow: hidden;
        }
        .empty-card-body {
          display: flex;
          flex-direction: column;
          align-items: center;
          text-align: center;
          padding: var(--sl-spacing-large);
        }
        .empty-icon-circle {
          width: 72px;
          height: 72px;
          border-radius: 50%;
          background: color-mix(
            in srgb,
            var(--sl-color-primary-600) 15%,
            transparent
          );
          color: var(--sl-color-primary-600);
          display: flex;
          align-items: center;
          justify-content: center;
          margin-bottom: var(--sl-spacing-medium);
        }
        .empty-icon-circle sl-icon {
          font-size: 2.5rem;
        }
        .empty-card-title {
          margin: 0 0 var(--sl-spacing-2x-small);
          font-size: 1.25rem;
          font-weight: 700;
          color: var(--sl-color-neutral-900);
        }
        .empty-card-desc {
          margin: 0 0 var(--sl-spacing-large);
          max-width: 440px;
          font-size: 0.95rem;
          line-height: 1.55;
          color: var(--sl-color-neutral-600);
        }
        .empty-cta-btn {
          width: 100%;
          max-width: 280px;
        }
      `,
    ],
  ];

  @state() private flows: FlowListItem[] = [];
  @state() private presets: FlowListItem[] = [];
  @state() private presetsLoading = false;
  @state() private executions: FlowExecution[] = [];
  @state() private activeExecutions: FlowExecution[] = [];
  @state() private trackerNames: Record<string, string> = {};
  @state() private isLoading = true;
  @state() private flowSnapshotTotal: number | null = null;
  /** Classic: flows that match the filters, and flows in the account. */
  @state() private matched = 0;
  @state() private accountFlows = 0;
  @state() private loadingMoreFlows = false;
  @state() private moreFlowsFailed = false;
  /** Classic: what the loaded rows answer, and what was last asked for. */
  private loadedQuery = '';
  private loadedFilters = '';
  private loadedSince = '';
  private askedQuery = '';
  private selectionFilters = '';
  /** A page that brought nothing new would only come again. */
  private moreFlowsEnded = false;
  private moreFlowsRead = 0;
  /** Types of the account's flows, also of those a filter leaves out. */
  @state() private flowTypes: ReadonlyMap<string, string> = new Map();

  /** An account with flows, whether or not the filters match any. */
  private get hasFlows(): boolean {
    return (
      this.flows.length > 0 || this.accountFlows > 0 || this.hasActiveFilters
    );
  }

  /** What decides which flows are listed; the range only counts failures. */
  private get filterKey(): string {
    const { filters, range } = this;
    const window = filters.statuses.includes('failing') ? range : null;
    return JSON.stringify([filters, window]);
  }

  /** Names break ties, so equal rows keep one order on every page. */
  private get serverSort(): string[] {
    const { sort } = this.query;
    return sort.some((key) => key.replace('-', '') === 'flow')
      ? sort
      : [...sort, 'flow'];
  }

  private get queryKey(): string {
    return JSON.stringify([this.filterKey, this.serverSort]);
  }

  /** The loaded rows are the ones the page now asks for. */
  private get rowsCurrent(): boolean {
    return (
      this.loadedQuery === this.queryKey && this.flowRowsRange === this.range
    );
  }

  /** Only the plain list is saved, and only it may stand in for a read. */
  private get plainQuery(): boolean {
    return !this.hasActiveFilters && this.query.sort.join() === '-last_run';
  }

  private get hasMoreFlows(): boolean {
    return (
      !this.paged &&
      !this.showingFlowSnapshot &&
      !this.moreFlowsEnded &&
      this.matched > this.flows.length
    );
  }

  /** Loads the next flows as the reader nears the last one. */
  protected readonly nearEnd = new NearEnd(this, {
    marker: () => this.renderRoot.querySelector('.load-more'),
    ready: () =>
      !this.loadingMoreFlows && !this.moreFlowsFailed && this.rowsCurrent,
    load: () => void this.loadMoreFlows(),
  });

  private get showingFlowSnapshot(): boolean {
    return this.flowSnapshotTotal !== null;
  }

  private get hasPartialFlowSnapshot(): boolean {
    return (
      this.flowSnapshotTotal !== null &&
      this.flowSnapshotTotal > this.flows.length
    );
  }
  /** Set when the flows fetch failed, so the page says so instead of "none". */
  @state() private loadError: string | null = null;
  @state() private triggeringFlowId: string | null = null;
  @state() private showPresets = true;
  @state() private expandedDescription: {
    title: string;
    description: string;
  } | null = null;

  @state() private currentView: FlowsViewMode = loadInitialFlowsViewMode();
  @state() private narrowViewport = false;
  @state() private filters: FlowFilterState = { ...EMPTY_FLOW_FILTERS };
  @state() private range: FlowRange = 'month';
  /**
   * Columns, sort, widths, density. The view keeps its own filters (they
   * persist with the view mode and feed the cards too); the model sorts what
   * they let through, for the table and the cards alike.
   */
  readonly table = new ListTable<FlowListRow>(this, {
    listId: 'flows',
    getRowId: (row) => row.id,
    columns: this.flowColumns(),
    defaultSorting: [{ id: 'last_run', desc: true }],
    persist: ['columnVisibility', 'columnSizing', 'density'],
    url: true,
  });

  @state() private presetsFailed = false;
  private presetsLoaded = false;
  private unsubscribe?: () => void;
  private hasInitializedPresetVisibility = false;
  private narrowViewportSubscription: NarrowViewportSubscription | null = null;

  consoleSession?: FlowListSession;
  private paged?: PagedFlows;
  private classicPermissions?: string[] | null;
  private stopProfile?: () => void;
  private renewing = false;
  private summaryReads = new AbortController();

  async openConsoleForm(request: FormRequest): Promise<void> {
    await this.paged?.openConsoleForm(request);
  }

  private attached = false;
  private injected = false;
  private connection = 0;
  private pageRows: FlowListRow[] = [];
  private selectionQuery?: FlowQuery;
  private sortedOffPage = new Set<string>();
  private searchTimer?: number;
  private observer?: ResizeObserver;
  @state() private paneWidth = 0;
  @state() private filterPanel = false;
  @state() private phoneCards = false;
  @state() private detailId?: string;
  @state() private presetDialog = false;
  /** Grouping of the new console's list; empty for the ungrouped table. */
  @state() private groupBy: FlowGroupBy | '' = '';
  @state() private groupCount?: ConsoleCount;

  async connectedCallback(): Promise<void> {
    super.connectedCallback();
    const connection = ++this.connection;
    this.injected = !!this.consoleSession;
    const session = this.consoleSession ?? (await resolvedFlowListSession());
    // Classic can have a verified reader without a preferences cache.
    const profile = session
      ? null
      : (currentUserProfile() ?? (await getUserProfile().catch(() => null)));
    if (!this.isConnected || connection !== this.connection) return;
    this.classicPermissions =
      hasConsoleIdentity(profile) && matchesConsoleReader(profile)
        ? profile.permissions
        : undefined;
    this.attached = true;
    this.startList(session);
  }

  private get permissions(): string[] | null | undefined {
    return this.consoleSession
      ? this.consoleSession.permissions
      : this.classicPermissions;
  }

  private get classicDenied(): boolean {
    return (
      !this.consoleSession?.enabled &&
      (this.permissions === undefined
        ? hasCurrentConsoleLogin()
        : !hasPermission(this.permissions, 'view_flows'))
    );
  }

  private get canViewCost(): boolean {
    return (
      !this.renewing &&
      !this.consoleSession?.cache.disposed &&
      !this.paged?.usageRefused &&
      this.permissions !== undefined &&
      hasPermission(this.permissions, 'view_flows') &&
      hasPermission(this.permissions, 'view_cost')
    );
  }

  /** Retire held summaries without losing the mounted rows or checked ids. */
  private withdrawUsage(): void {
    this.summaryReads.abort();
    this.summaryReads = new AbortController();
    ++this.statsLoadGeneration;
    if (this.paged) this.paged.withdrawUsage();
    else withholdFlowUsage(this.flows);
    this.requestUpdate();
  }

  private acceptProfile = (profile: UserProfile): void => {
    // The shell replaces a scoped cache before notifying this reader.
    if (
      this.consoleSession?.cache.disposed ||
      !hasConsoleIdentity(profile) ||
      !matchesConsoleReader(profile)
    )
      return;
    const renewed = this.renewing;
    const denied = this.classicDenied;
    const priced = this.canViewCost;
    this.renewing = false;
    if (!this.consoleSession) {
      this.classicPermissions = profile.permissions;
      if (denied !== this.classicDenied) {
        this.stopList();
        this.resetList();
        this.startList();
        return;
      }
      if (!renewed && priced !== this.canViewCost) {
        this.withdrawUsage();
        // A reduction can also interrupt the first page or a range change.
        if (this.flowRowsRange !== this.range && !this.classicDenied)
          void this.loadData();
      }
    }
    this.requestUpdate();
    if (!renewed || !hasPermission(profile.permissions, 'view_flows')) return;
    if (!this.paged) void this.loadData();
    else if (this.paged.allowed && !this.groupBy)
      void this.paged.pager.refresh();
  };

  private get availableColumns(): Array<ListColumn<FlowListRow>> {
    return this.table.columns.filter((column) => column.available?.() ?? true);
  }

  private get allowedSorting() {
    const columns = this.availableColumns;
    return this.table.sorting.filter(({ id }) =>
      columns.some((column) => column.id === id)
    );
  }

  private get query(): FlowQuery {
    return {
      filters: this.filters,
      range: this.range,
      sort: this.allowedSorting.map(({ id, desc }) => (desc ? '-' : '') + id),
    };
  }

  private startList(session?: FlowListSession): void {
    this.consoleSession = session;
    this.renewing = false;
    this.stopProfile = onUserProfileRead(this.acceptProfile);
    this.unsubscribeCacheReset = onApiCachesInvalidated((reason) => {
      if (reason === 'refresh') {
        // Keep the search and selection while the shell verifies this login.
        this.renewing = true;
        this.withdrawUsage();
      } else if (!this.paged) {
        this.stopList();
        this.resetList();
        this.classicPermissions = [];
      }
    });
    if (this.classicDenied) {
      this.isLoading = false;
      this.requestUpdate();
      return;
    }
    for (const column of this.table.columns)
      column.headerTitle = session?.enabled
        ? 'Sort all matching flows. Shift-click to add a secondary sort.'
        : undefined;
    this.currentView = loadInitialFlowsViewMode();
    window.addEventListener('focus', this.refreshOnReturn);
    document.addEventListener('visibilitychange', this.handleVisibilityChange);
    if (session?.enabled) {
      this.isLoading = false;
      const paged = (this.paged = new PagedFlows(this, session, (busy) => {
        this.isLoading = busy;
        this.requestUpdate();
      }));
      window.addEventListener('popstate', this.onGroupingPop);
      this.defaultApplied = !!(addressGrouping() || savedGrouping());
      this.groupBy = addressGrouping()
        ? readGrouping()
        : (paged.backGrouping ?? readGrouping());
      const options = readPinOptions('flows');
      if (options.view === 'cards' || options.view === 'list')
        this.currentView = options.view;
      const back =
        paged.backQuery ??
        (Object.keys(options).length
          ? {
              range: 'month' as FlowRange,
              sort: options.sort?.split(',') || ['-last_run'],
              filters: {
                query: '',
                statuses: [],
                presets: options.preset?.split(',') || [],
              },
            }
          : undefined);
      if (back) {
        this.filters = back.filters;
        this.range = back.range;
        this.table.setSorting(
          back.sort.map((key) => ({
            id: key.replace(/^-/, ''),
            desc: key.startsWith('-'),
          }))
        );
      }
      // The address wins over the restored visit for whatever it names, so a
      // shared or reloaded link shows the same status, type and range.
      const named = addressFilters();
      this.filters = {
        ...this.filters,
        statuses: named.statuses ?? this.filters.statuses,
        presets: named.presets ?? this.filters.presets,
      };
      if (named.range) this.range = named.range;
      this.paneWidth = this.clientWidth || innerWidth;
      this.observer = new ResizeObserver(([entry]) => {
        if (entry.contentRect.width) this.paneWidth = entry.contentRect.width;
      });
      this.observer.observe(this);
      paged.connect(
        this.query,
        () => this.loadInFlight(),
        (event) => this.noteRun(event),
        this.groupBy
      );
      if (paged.allowed) {
        void this.loadInFlight();
        if (paged.can('view_trackers')) void this.loadTrackerNames();
        void this.ensurePresetsLoaded();
      }
      this.requestUpdate();
      return;
    }
    this.narrowViewportSubscription = subscribeNarrowViewport((narrow) => {
      this.narrowViewport = narrow;
    });
    this.narrowViewport = this.narrowViewportSubscription.matches;
    const connection = this.connection;
    void this.loadData().then(() => {
      if (this.attached && !this.paged && this.connection === connection)
        this.connectWebSocket();
    });
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.attached = false;
    this.stopList();
    if (!this.injected) this.consoleSession = undefined;
  }

  private stopList(): void {
    ++this.connection;
    clearTimeout(this.searchTimer);
    this.observer?.disconnect();
    this.paged?.disconnect();
    this.paged = undefined;
    this.stopProfile?.();
    this.stopProfile = undefined;
    this.summaryReads.abort();
    this.summaryReads = new AbortController();
    this.unsubscribeCacheReset?.();
    this.unsubscribeCacheReset = null;
    ++this.flowsLoadGeneration;
    ++this.statsLoadGeneration;
    this.activity.reset();
    this.activeUnknown = false;
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    window.removeEventListener('focus', this.refreshOnReturn);
    window.removeEventListener('popstate', this.onGroupingPop);
    document.removeEventListener(
      'visibilitychange',
      this.handleVisibilityChange
    );
    this.narrowViewportSubscription?.disconnect();
    this.narrowViewportSubscription = null;
  }

  private resetList(): void {
    this.forgetRows();
    this.askedQuery = this.selectionFilters = '';
    this.flowTypes = new Map();
    this.pageRows = [];
    this.selectionQuery = undefined;
    this.groupCount = undefined;
    this.sortedOffPage.clear();
    this.triggeringFlowId = null;
    this.table.data = [];
    this.presets = [];
    this.presetsLoaded = this.presetsLoading = this.presetsFailed = false;
    this.executions = this.activeExecutions = [];
    this.trackerNames = {};
    this.flowSnapshotTotal = this.flowRowsRange = this.loadError = null;
    this.presetDialog = this.filterPanel = false;
    this.detailId = undefined;
    this.expandedDescription = null;
    this.hasInitializedPresetVisibility = false;
    this.filters = { ...EMPTY_FLOW_FILTERS };
    this.range = 'month';
    this.selection.setItems([]);
  }

  private activeRead = 0;

  private get visibleActiveExecutions(): FlowExecution[] {
    if (this.loadError && !this.flows.length) return [];
    return this.activeExecutions.filter((run) => this.historyVisible(run));
  }

  private async loadInFlight(): Promise<void> {
    const paged = this.paged;
    if (!paged?.allowed) return;
    const read = ++this.activeRead;
    const active = await getFlowExecutions({
      limit: 20,
      status: [...IN_FLIGHT_EXECUTION_STATUSES],
    }).catch((error) => runReadFallback(error, this.activeExecutions));
    if (read === this.activeRead && paged === this.paged && paged.allowed)
      this.activeExecutions = active.filter((execution: FlowExecution) =>
        RUNNING_STATUSES.has(execution.status)
      );
  }

  /**
   * Re-read the runs in flight when this tab comes back.
   *
   * The list is otherwise only corrected by websocket status updates, and a
   * run stopped while it was still queued never produces one: nothing was
   * dispatched to publish it. Without this the page kept showing runs the
   * database had already marked STOPPED until a reload.
   */
  private refreshOnReturn = (): void => {
    if (!this.isConnected) return;
    // Coming back is not a change: it never interrupts a read in flight.
    if (this.paged) this.paged.returned();
    else {
      this.activeUnknown = true;
      this.activity.prompt();
    }
  };

  private handleVisibilityChange = (): void => {
    if (document.visibilityState === 'visible') this.refreshOnReturn();
  };

  /**
   * The view actually painted. On a phone a seven-column table would either
   * scroll sideways or crush every cell, so `list` renders as cards.
   */
  private get effectiveView(): FlowsViewMode {
    return effectiveViewMode(
      this.currentView,
      this.narrowViewport
    ) as FlowsViewMode;
  }

  private handleSearchChange(event: CustomEvent<{ value: string }>) {
    if (this.paged) {
      clearTimeout(this.searchTimer);
      const query = event.detail.value;
      this.searchTimer = window.setTimeout(
        () => {
          this.filters = { ...this.filters, query };
        },
        query ? 180 : 0
      );
      return;
    }
    this.searchTyped = true;
    this.filters = { ...this.filters, query: event.detail.value };
  }

  /** The change of query on its way is typing, which is still going on. */
  private searchTyped = false;

  /** Classic: the server searches, filters and sorts, so a change asks it. */
  private followQuery(): void {
    const query = this.queryKey;
    if (!this.askedQuery || query === this.askedQuery) return;
    this.askedQuery = query;
    const wait = this.searchTyped && this.filters.query ? 180 : 0;
    this.searchTyped = false;
    clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => this.reloadRows(), wait);
  }

  /** Reads the rows again after a write, or for another query. */
  private reloadRows(): void {
    if (!this.isConnected || this.paged || this.renewing || this.classicDenied)
      return;
    if (this.isLoading) void this.loadData();
    else void this.loadRangeStats();
  }

  private handleViewChange(event: CustomEvent<{ value: ListViewMode }>) {
    if (event.detail.value === 'canvas') {
      return;
    }
    this.currentView = event.detail.value;
    saveViewMode(VIEW_MODE_KEY, event.detail.value);
  }

  /**
   * The start of the page range, as the gateway summary wants it.
   *
   * Each window is what its label says. "30d" is 30×24h, not
   * `setMonth(getMonth() - 1)`: a calendar month is 28 to 31 days, so the
   * label and the window disagreed by up to three days depending on which
   * month it was read in. "1y" stays a calendar year, which is what that
   * label means.
   */
  private rangeStartDate(): string {
    return rangeStartDate(this.range);
  }

  private get rangeLabel(): string {
    return this.labelForRange(this.range);
  }

  private labelForRange(range: FlowRange): string {
    if (range === 'day') return '24h';
    if (range === 'week') return '7d';
    if (range === 'year') return '1y';
    return '30d';
  }

  private flowsLoadGeneration = 0;
  private statsLoadGeneration = 0;
  private flowRowsRange: FlowRange | null = null;
  private unsubscribeCacheReset: (() => void) | null = null;

  private restoreFlowSnapshot(
    scope: Promise<ConsoleSnapshotScope | null>,
    range: FlowRange,
    isCurrent: () => boolean
  ): void {
    void scope.then((identity) => {
      if (!isCurrent() || this.flowRowsRange === range || !this.plainQuery)
        return;
      const snapshot = readMigratedSnapshot(
        identity,
        FLOW_SNAPSHOT_PREFIX + range,
        LEGACY_FLOW_SNAPSHOT_PREFIX + range,
        savedFlowList
      );
      if (!snapshot) return;
      this.flows = snapshot.rows;
      this.flowRowsRange = range;
      this.flowSnapshotTotal = snapshot.total;
      this.isLoading = false;
    });
  }

  /**
   * Reads the flows the list shows: its first page, or as many again as are
   * loaded when the query is the same.
   */
  private async readFlows(): Promise<FlowRows> {
    const same = this.rowsCurrent;
    // A page on its way was asked for the rows that this read replaces, so
    // this read brings it instead. Until then no other read may ask for it.
    const more = same && this.loadingMoreFlows;
    this.dropMoreRead();
    const read = this.moreFlowsRead;
    this.loadingMoreFlows = more;
    try {
      return await this.readRows(
        same
          ? Math.max(
              FLOW_PAGE_SIZE,
              this.flows.length + (more ? FLOW_PAGE_SIZE : 0)
            )
          : FLOW_PAGE_SIZE
      );
    } finally {
      if (read === this.moreFlowsRead) this.loadingMoreFlows = false;
    }
  }

  private async readRows(wanted: number): Promise<FlowRows> {
    const { signal } = this.summaryReads;
    const query = (this.askedQuery = this.queryKey);
    const filters = this.filterKey;
    const since = this.rangeStartDate();
    const list = { ...this.listFilters(since), sort: this.serverSort, signal };
    const account = this.hasActiveFilters
      ? getFlowSummaryPage({ skip: 0, limit: 0, signal }).then(
          ({ total }) => total,
          () => null
        )
      : undefined;
    const rows = new Map<string, FlowSummary>();
    let skip = 0;
    let matched = 0;
    do {
      const limit = Math.min(FLOW_SUMMARY_PAGE_SIZE, wanted - skip);
      const page = await getFlowSummaryPage({ ...list, skip, limit });
      for (const flow of page.flows)
        if (!rows.has(flow.id)) rows.set(flow.id, flow);
      matched = page.total;
      skip += limit;
    } while (skip < Math.min(wanted, matched));
    return {
      flows: [...rows.values()],
      matched,
      account: account ? await account : matched,
      query,
      filters,
      since,
    };
  }

  private listFilters(statsSince: string): FlowListFilters {
    const { query, presets, statuses } = this.filters;
    return { search: query, types: presets, statuses, statsSince };
  }

  private dropMoreRead(): void {
    ++this.moreFlowsRead;
    this.loadingMoreFlows = this.moreFlowsFailed = this.moreFlowsEnded = false;
  }

  private loadMoreFlows = async (): Promise<void> => {
    if (this.loadingMoreFlows || !this.hasMoreFlows) return;
    const read = ++this.moreFlowsRead;
    const { flows } = this;
    this.loadingMoreFlows = true;
    this.moreFlowsFailed = false;
    const scope = getConsoleSnapshotScope(['view_flows']);
    try {
      const page = await getFlowSummaryPage({
        ...this.listFilters(this.loadedSince),
        sort: this.serverSort,
        skip: flows.length,
        limit: FLOW_PAGE_SIZE,
        signal: this.summaryReads.signal,
      });
      if (read !== this.moreFlowsRead) return;
      const known = new Set(this.flows.map((flow) => flow.id));
      const added = page.flows
        .filter((flow) => !known.has(flow.id))
        .map(flowSummaryRow);
      if (!this.canViewCost) withholdFlowUsage(added);
      // Rows that changed meanwhile can hold this page; the next one may not.
      this.moreFlowsEnded = !added.length && flows === this.flows;
      this.matched = page.total;
      this.flows = [...this.flows, ...added];
      this.noteTypes();
    } catch (error) {
      if (read !== this.moreFlowsRead) return;
      if (this.withdrawCostSort(error)) return;
      if (this.clearRefusedFlowSnapshot(error, scope))
        this.loadError = 'Access to flows is unavailable.';
      else {
        console.error('Failed to load more flows:', error);
        this.moreFlowsFailed = true;
      }
    } finally {
      if (read === this.moreFlowsRead) this.loadingMoreFlows = false;
    }
  };

  /** The reader may see the flows but no longer their order by spend. */
  private withdrawCostSort(error: unknown): boolean {
    if (!(error instanceof ApiError) || error.message !== FLOW_COST_REFUSED)
      return false;
    this.table.setSorting(
      this.table.sorting.filter(({ id }) => id !== 'cost' && id !== 'tokens')
    );
    return true;
  }

  /**
   * Select all: the rows on the page and, for the others, only what a bulk
   * action has to know. They count as selected before they are loaded.
   */
  private async readSelection(): Promise<FlowListRow[] | null> {
    const { filterKey, connection } = this;
    if (this.loadedFilters !== filterKey) return null;
    const { signal } = this.summaryReads;
    try {
      const choices = await getFlowChoices('select', {
        ...this.listFilters(this.loadedSince),
        signal,
      });
      if (
        signal.aborted ||
        connection !== this.connection ||
        filterKey !== this.filterKey
      )
        return null;
      const loaded = new Set(this.pageRows.map((row) => row.id));
      const others = choices.filter(({ id }) => !loaded.has(id));
      return [
        ...this.pageRows,
        ...this.rowsOf(others.map((flow) => ({ ...flow }))),
      ];
    } catch (error) {
      if (!signal.aborted) {
        console.error('Failed to select all flows:', error);
        showToast('Could not select all flows. Try again.', 'danger');
      }
      return null;
    }
  }

  /** Remember the types on the page: a filter narrows the rows, not these. */
  private noteTypes(types: Iterable<readonly [string, string]> = []): void {
    const known = new Map(this.flowTypes);
    for (const [id, label] of types) known.set(id, label);
    for (const { source_preset_id: id } of this.flows)
      if (!known.has(id || 'custom'))
        known.set(id || 'custom', id ? 'From a preset' : 'Custom flow');
    this.flowTypes = known;
  }

  /** The Type filter offers every type, also of flows not loaded yet. */
  private async loadFlowTypes(): Promise<void> {
    if (this.paged || this.accountFlows <= this.flows.length) return;
    const { connection } = this;
    try {
      let cursor: string | null = null;
      do {
        const page: CursorList<FlowGroup> = await flowGroups(
          'preset',
          {},
          cursor,
          100
        );
        if (connection !== this.connection) return;
        this.noteTypes(
          page.items.map(({ key, label }) =>
            key === 'none' ? ['custom', 'Custom flow'] : [key, label]
          )
        );
        // An empty page or a cursor that does not move ends the walk.
        const next: string | null = page.next_cursor;
        cursor = page.items.length && next !== cursor ? next : null;
      } while (cursor);
    } catch (error) {
      console.error('Failed to load flow types:', error);
    }
  }

  private acceptFlowRows(
    read: FlowRows,
    scope: Promise<ConsoleSnapshotScope | null>,
    range: FlowRange,
    isCurrent: () => boolean
  ): void {
    const ids = new Set(read.flows.map((flow) => flow.id));
    // Flows that were loaded while this read was under way follow the others.
    const later =
      this.loadedQuery === read.query &&
      this.flowRowsRange === range &&
      !this.showingFlowSnapshot
        ? this.flows
            .slice(Math.max(FLOW_PAGE_SIZE, read.flows.length))
            .filter((flow) => !ids.has(flow.id))
            .slice(0, Math.max(0, read.matched - read.flows.length))
        : [];
    this.flows = [...read.flows.map(flowSummaryRow), ...later];
    this.matched = read.matched;
    if (read.account !== null) this.accountFlows = read.account;
    this.loadedQuery = read.query;
    this.loadedFilters = read.filters;
    this.loadedSince = read.since;
    this.noteTypes();
    if (!this.canViewCost) withholdFlowUsage(this.flows);
    this.flowRowsRange = range;
    this.flowSnapshotTotal = null;
    this.loadError = null;
    const rows = this.flows;
    // The saved list opens the page on its next visit, which has no filters.
    if (!this.plainQuery) return;
    void scope.then((identity) => {
      if (!isCurrent()) return;
      // A sibling can write again while this read is in flight.
      removeConsoleSnapshot(identity, LEGACY_FLOW_SNAPSHOT_PREFIX + range);
      if (rows.length)
        writeConsoleSnapshot(identity, FLOW_SNAPSHOT_PREFIX + range, {
          rows: flowSnapshot(rows),
          total: read.matched,
        });
      else removeConsoleSnapshot(identity, FLOW_SNAPSHOT_PREFIX + range);
    });
  }

  private invalidateFlowSnapshots(
    scope: Promise<ConsoleSnapshotScope | null>
  ): void {
    // Older stats requests predate the successful write and must not restore it.
    ++this.statsLoadGeneration;
    void scope.then(removeFlowSnapshots);
  }

  private clearRefusedFlowSnapshot(
    error: unknown,
    scope: Promise<ConsoleSnapshotScope | null>
  ): boolean {
    if (!(error instanceof ApiError) || ![401, 403].includes(error.status))
      return false;
    this.forgetRows();
    this.flowRowsRange = null;
    this.flowSnapshotTotal = null;
    void scope.then(removeFlowSnapshots);
    return true;
  }

  private forgetRows(): void {
    this.dropMoreRead();
    this.flows = [];
    this.matched = this.accountFlows = 0;
    this.loadedQuery = this.loadedFilters = '';
  }

  loadData(): Promise<void> {
    if (this.classicDenied || this.renewing) return Promise.resolve();
    return this.activity.run(() => this.readData());
  }

  private async readData(): Promise<void> {
    const generation = ++this.flowsLoadGeneration;
    const statsGeneration = ++this.statsLoadGeneration;
    const range = this.range;
    const scope = getConsoleSnapshotScope(['view_flows']);
    const isCurrent = () =>
      generation === this.flowsLoadGeneration &&
      statsGeneration === this.statsLoadGeneration &&
      range === this.range;
    let refused = false;
    this.isLoading = this.flows.length === 0;
    this.loadError = null;
    let resorted = false;
    this.restoreFlowSnapshot(scope, range, () => !refused && isCurrent());
    try {
      // Defer /flows/presets (~38KB) until the presets UI is shown or a flow
      // turns out to have been cloned from one.
      //
      // The flows call is the one that can empty the page, so its failure is
      // caught and shown rather than left to become an unhandled rejection
      // that skips the socket and renders "No flows yet" over an account that
      // has flows.
      const read = ++this.activeRead;
      void getFlowExecutions({
        limit: 20,
        status: [...IN_FLIGHT_EXECUTION_STATUSES],
      })
        .catch((error) => runReadFallback(error, this.activeExecutions))
        .then((executions) => {
          if (
            generation === this.flowsLoadGeneration &&
            read === this.activeRead
          )
            this.activeExecutions = executions;
        });
      // Tracker names only label the Trigger column. Asked with the
      // summary, not after it, so the column does not wait a second round
      // trip behind the slowest read on the page.
      void this.loadTrackerNames();
      let failure = '';
      const flows = await this.readFlows().catch((error) => {
        if (isCurrent()) {
          resorted = this.withdrawCostSort(error);
          refused = !resorted && this.clearRefusedFlowSnapshot(error, scope);
        }
        console.error('Failed to load flows:', error);
        const reason =
          error instanceof Error && error.message
            ? error.message.trim()
            : 'The request did not complete';
        failure = /[.!?]$/.test(reason) ? reason : `${reason}.`;
        return null;
      });
      if (!isCurrent()) return;
      if (resorted) return this.readData();
      if (flows === null) {
        // The card's title already says the flows could not be loaded, so
        // this holds the reason, not a second copy of the title.
        this.loadError = failure;
        return;
      }
      this.loadError = null;
      this.acceptFlowRows(flows, scope, range, isCurrent);
      if (!this.hasFlows) {
        this.showPresets = true;
      } else if (!this.hasInitializedPresetVisibility) {
        this.showPresets = false;
      }
      this.hasInitializedPresetVisibility = true;

      // /flows/presets is large, so it loads only when the presets UI is
      // shown (an empty account, "Show presets" or Create flow). Until then a
      // cloned flow reads "From a preset" (#1695).
      if (this.showPresets) {
        void this.ensurePresetsLoaded();
      }
      // The 200-run executions sample is only a fallback for a summary that
      // predates `stats_since`; the server counts runs and the last run time
      // itself (#1695).
      if (!this.countsFromServer) {
        void getFlowExecutions({ limit: EXECUTIONS_SAMPLE_LIMIT })
          .catch((error) => runReadFallback(error, this.executions))
          .then((executions) => {
            if (generation === this.flowsLoadGeneration)
              this.executions = executions;
          });
      }
    } finally {
      if (
        generation === this.flowsLoadGeneration &&
        statsGeneration === this.statsLoadGeneration
      )
        this.isLoading = false;
    }
  }

  /**
   * Re-read the flows for a new range.
   *
   * Runs, failures and spend are all per-range, so a range change refetches
   * them together. The page keeps its current numbers on screen while the
   * request is in flight instead of blanking to a spinner (DESIGN.md, "A
   * range change is not a page load").
   */
  private async loadRangeStats(): Promise<void> {
    if (this.renewing) return;
    const generation = ++this.statsLoadGeneration;
    const lifecycle = this.flowsLoadGeneration;
    const range = this.range;
    const scope = getConsoleSnapshotScope(['view_flows']);
    this.loadError = null;
    const isCurrent = () =>
      generation === this.statsLoadGeneration &&
      lifecycle === this.flowsLoadGeneration &&
      range === this.range;
    let refused = false;
    this.restoreFlowSnapshot(scope, range, () => !refused && isCurrent());
    try {
      const flows = await this.readFlows();
      if (
        generation !== this.statsLoadGeneration ||
        lifecycle !== this.flowsLoadGeneration ||
        range !== this.range
      )
        return;
      this.acceptFlowRows(flows, scope, range, isCurrent);
    } catch (error) {
      // Keep the numbers already on screen; they name their own window.
      if (isCurrent()) {
        if (this.withdrawCostSort(error)) return;
        refused = this.clearRefusedFlowSnapshot(error, scope);
        // Rows of another search, filter or order would pass for its result.
        if (this.loadedQuery !== this.queryKey) this.flows = [];
        this.loadError = refused
          ? 'Access to flows is unavailable.'
          : 'Could not refresh the flow statistics.';
      }
      console.error('Failed to refresh flow stats:', error);
    } finally {
      if (
        generation === this.statsLoadGeneration &&
        lifecycle === this.flowsLoadGeneration
      )
        this.isLoading = false;
    }
  }

  /**
   * `trigger_event_source` is a tracker id for tracker triggers, so the
   * Trigger column needs the names. A failure is not fatal: the column falls
   * back to the event types.
   */
  private async loadTrackerNames(): Promise<void> {
    const connection = this.connection;
    try {
      const trackers = await getTrackers();
      if (connection !== this.connection) return;
      const names: Record<string, string> = {};
      for (const tracker of trackers || []) {
        if (tracker?.id) names[tracker.id] = tracker.name || tracker.id;
      }
      this.trackerNames = names;
    } catch (error) {
      if (connection === this.connection) this.trackerNames = {};
    }
  }

  private async ensurePresetsLoaded(): Promise<void> {
    if (this.presetsLoaded || this.presetsLoading) {
      return;
    }
    const connection = this.connection;
    this.presetsLoading = true;
    this.presetsFailed = false;
    try {
      const presets = await getFlowPresetSummaries();
      if (connection !== this.connection) return;
      this.presets = this.sortPresets(presets);
      this.presetsLoaded = true;
    } catch (error) {
      if (connection !== this.connection) return;
      this.presetsFailed = true;
      console.error('Failed to load flow presets:', error);
    } finally {
      if (connection === this.connection) this.presetsLoading = false;
    }
  }

  /** The shortest gap between two reads that only live activity asked for. */
  static summaryRefreshDelayMs = PASSIVE_FLOOR_MS;

  private activeUnknown = false;
  private readonly activity = new ActivityRefresh(
    () => void this.refreshPassively(),
    () => (this.constructor as typeof FlowsView).summaryRefreshDelayMs
  );

  /**
   * Classic: check the server-counted Last run, runs and spend behind the
   * rows a run event already updated. The runs in flight are read again only
   * when the events could not keep them current.
   */
  private async refreshPassively(): Promise<void> {
    if (!this.isConnected || this.paged || this.renewing || this.classicDenied)
      return;
    const active = this.activeUnknown || !this.countsFromServer;
    this.activeUnknown = false;
    await this.activity.run(async () => {
      await Promise.all([
        this.refreshSummaryStats(),
        active ? this.readRuns() : undefined,
      ]);
    });
  }

  private async refreshSummaryStats(): Promise<void> {
    // The timer can outlive the rows that scheduled it. Once dispatched,
    // each refresh supersedes older answers, including their snapshot writes.
    if (this.renewing || !this.countsFromServer) return;
    const stats = ++this.statsLoadGeneration;
    const lifecycle = this.flowsLoadGeneration;
    const range = this.range;
    const scope = getConsoleSnapshotScope(['view_flows']);
    const isCurrent = () =>
      stats === this.statsLoadGeneration &&
      lifecycle === this.flowsLoadGeneration &&
      range === this.range;
    try {
      const flows = await this.readFlows();
      if (isCurrent()) this.acceptFlowRows(flows, scope, range, isCurrent);
    } catch (error) {
      if (!isCurrent() || this.withdrawCostSort(error)) return;
      if (this.clearRefusedFlowSnapshot(error, scope)) {
        this.loadError = 'Access to flows is unavailable.';
      } else if (this.showingFlowSnapshot || this.flowRowsRange !== range) {
        // Settle the notice if this refresh overtook a saved list or range
        // change. Leave an already current list and its selection alone.
        this.loadError = 'Could not refresh the flow statistics.';
      }
      console.error('Failed to refresh flow stats:', error);
    }
  }

  async refreshExecutions() {
    if (this.renewing || this.classicDenied) return;
    if (this.paged) {
      this.paged.invalidate();
      await this.loadInFlight();
      return;
    }
    void this.activity.run(() => this.refreshSummaryStats());
    await this.readRuns();
  }

  private async readRuns(): Promise<void> {
    const connection = this.connection;
    const read = ++this.activeRead;
    const [executions, activeExecutions] = await Promise.all([
      this.countsFromServer
        ? Promise.resolve(this.executions)
        : getFlowExecutions({ limit: EXECUTIONS_SAMPLE_LIMIT }).catch((error) =>
            runReadFallback(error, this.executions)
          ),
      getFlowExecutions({
        limit: 20,
        status: [...IN_FLIGHT_EXECUTION_STATUSES],
      }).catch((error) => runReadFallback(error, this.activeExecutions)),
    ]);
    if (connection !== this.connection || read !== this.activeRead) return;
    this.executions = executions;
    this.activeExecutions = (activeExecutions || []).filter(
      (execution: FlowExecution) => RUNNING_STATUSES.has(execution.status)
    );
  }

  private connectWebSocket() {
    this.unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      (message: any) => this.handleWebSocketMessage(message)
    );
  }

  private handleWebSocketMessage(message: any) {
    const event = runEvent(message);
    if (!event) return;
    this.flows = this.flows.map((flow) => {
      if (flow.id !== event.flow_id || !flow.execution_stats) return flow;
      const row = { ...flow, execution_stats: { ...flow.execution_stats } };
      applyRun(row, event);
      return row;
    });
    if (!this.noteRun(event)) this.activeUnknown = true;
    this.activity.request();
  }

  /**
   * Keep the runs in flight current from the event itself.
   *
   * @returns False when the event names a live run this list never saw.
   */
  private noteRun(event: RunEvent): boolean {
    const { execution_id: id, flow_id: flowId, payload } = event;
    const live = RUNNING_STATUSES.has(payload.status);
    const known = this.activeExecutions.some((run) => run.id === id);
    if (known)
      this.activeExecutions = live
        ? this.activeExecutions.map((run) =>
            run.id === id ? { ...run, status: payload.status } : run
          )
        : this.activeExecutions.filter((run) => run.id !== id);
    else if (live && event.type === 'execution_started' && flowId)
      this.activeExecutions = [
        {
          id,
          flow_id: flowId,
          flow_name: payload.flow_name,
          status: payload.status,
          start_time: event.timestamp ?? new Date().toISOString(),
        },
        ...this.activeExecutions,
      ].slice(0, 20);
    else return !live;
    return true;
  }

  // --- Rows ---

  /** Preset id to name, as far as the presets fetch has told us. */
  private get presetNames(): Record<string, string> {
    const names: Record<string, string> = {};
    for (const preset of this.presets) {
      if (preset.id) names[preset.id] = preset.name;
    }
    return names;
  }

  /** Runs inside the page range, newest first, grouped by flow. */
  private get runsInRange(): Map<
    string,
    { runs: number; failed: number; last: FlowExecution | null }
  > {
    const since = timeValue(this.rangeStartDate());
    const grouped = new Map<
      string,
      { runs: number; failed: number; last: FlowExecution | null }
    >();
    const ordered = [...this.executions].sort(
      (a, b) => timeValue(b.start_time) - timeValue(a.start_time)
    );
    for (const execution of ordered) {
      if (!execution.flow_id) continue;
      if (timeValue(execution.start_time) < since) continue;
      const entry = grouped.get(execution.flow_id) || {
        runs: 0,
        failed: 0,
        last: null,
      };
      entry.runs += 1;
      if (execution.status === 'FAILED') entry.failed += 1;
      // The list is sorted newest first, so the first row wins.
      entry.last = entry.last || execution;
      grouped.set(execution.flow_id, entry);
    }
    return grouped;
  }

  /** True when the executions sample filled up, so the counts are a floor. */
  private get executionsSampleIsFull(): boolean {
    return this.executions.length >= EXECUTIONS_SAMPLE_LIMIT;
  }

  /**
   * True when the server counted the runs for this range.
   *
   * It answers `execution_stats.since` when asked for a window, and then the
   * counts are the database's, not a tally of the 200 executions this page
   * happens to hold.
   */
  private get countsFromServer(): boolean {
    return (
      this.flows.some((flow) => Boolean(flow.execution_stats?.since)) ||
      // No flow matches the filters, which says nothing about the server.
      (!this.paged && !this.flows.length && this.accountFlows > 0) ||
      (this.flows.length > 0 &&
        this.flows.every((flow) => flow.execution_stats === null))
    );
  }

  private get sampleNote(): string {
    if (this.countsFromServer) return '';
    return this.executionsSampleIsFull
      ? ` (from the most recent ${EXECUTIONS_SAMPLE_LIMIT} runs)`
      : '';
  }

  get rows(): FlowListRow[] {
    return this.rowsOf(this.flows);
  }

  private rowsOf(flows: readonly FlowListItem[]): FlowListRow[] {
    const presetNames = this.presetNames;
    const runs = this.runsInRange;
    return flows.map((item) => {
      const flow = this.paged?.shared(item)
        ? { ...item, execution_stats: null }
        : item;
      // Only a legacy omission may fall back to a sample. An explicit null
      // supersedes even a sample loaded while the reader had wider access.
      const stats = flow.execution_stats;
      const entry = stats === null ? undefined : runs.get(flow.id);
      const status = flowStatusOf(flow);
      // Runs, failures and spend for the page range come from one place. The
      // server measures all three over the window the header names; the
      // sample is the fallback for a response that predates `stats_since`,
      // and then there is no spend to state, because the only figure the
      // page has for it was measured over a different window.
      const countsFromServer = Boolean(stats?.since);
      const rowRuns = countsFromServer
        ? Number(stats?.runs || 0)
        : entry?.runs || 0;
      const rowFailed = countsFromServer
        ? Number(stats?.failed || 0)
        : entry?.failed || 0;
      // Never use a lifetime figure or a sample to fill a missing window.
      const showUsage = this.canViewCost && countsFromServer && rowRuns > 0;
      const trigger =
        this.paged && flow.trigger_event_source === 'manual'
          ? { label: 'Manual', title: 'This flow runs when someone starts it.' }
          : flowTriggerSummary(flow, this.trackerNames);
      const lastRun = entry?.last || serverLastRun(stats);
      if (lastRun && this.paged)
        Object.assign(lastRun, this.paged.subject(flow));
      const presetId = flow.source_preset_id
        ? String(flow.source_preset_id)
        : '';
      return {
        id: flow.id,
        name: flow.name || 'Untitled flow',
        presetValue: presetId || 'custom',
        presetLabel: this.paged?.shared(flow)
          ? 'Shared'
          : this.paged && flow.is_preset
            ? 'Saved preset'
            : presetId
              ? presetNames[presetId] || 'From a preset'
              : 'Custom flow',
        icon: flow.icon || 'diagram-3',
        description: flow.description?.trim() || '',
        detailUrl: flowDetailUrl(flow),
        triggerLabel: trigger.label,
        triggerTitle: trigger.title,
        status,
        statusLabel: FLOW_STATUS_LABELS[status],
        lastRun,
        lastRunAt:
          entry?.last?.start_time ||
          (countsFromServer ? stats?.last_run_at : null) ||
          null,
        runs: stats === null ? null : rowRuns,
        failed: stats === null ? null : rowFailed,
        tokenUsage: showUsage ? (stats?.token_usage ?? null) : null,
        cost: showUsage ? flowAmount(stats?.cost) : null,
        unpricedRequests: showUsage ? stats?.window_unpriced_requests : null,
        countsFromServer,
        source: flow,
      };
    });
  }

  /** The loaded rows, filtered and in the order the server gave them. */
  get visibleRows(): FlowListRow[] {
    return this.pageRows;
  }

  /**
   * Prunes the selection to the rows this pass will paint, before anything
   * renders. The bulk bar sits above the list and cards branches, so pruning
   * inside either of them would leave the bar counting rows a filter or a
   * search had already taken off the page for a frame.
   */
  protected willUpdate(): void {
    // The shell publishes the new session and requests an update on the
    // existing leaf. Retire both subscriptions and outstanding reads before
    // painting a different frame or scope.
    if (this.attached && !this.injected) {
      const current = flowListSession();
      if (
        current &&
        (this.consoleSession?.enabled !== current.enabled ||
          this.consoleSession?.cache !== current.cache)
      ) {
        this.stopList();
        this.resetList();
        this.startList(current);
      }
    }
    if (
      this.attached &&
      !this.renewing &&
      !this.canViewCost &&
      this.allowedSorting.length !== this.table.sorting.length
    )
      this.table.setSorting(this.allowedSorting);
    if (this.paged) {
      if (!this.paged.allowed) {
        this.resetList();
        return;
      }
      this.applyLargeDefault(this.paged.pager.count?.total);
      const query = this.query;
      if (!this.renewing) this.paged.update(query, this.groupBy);
      const pager = this.paged.pager;
      this.flows = pager.rows;
      this.pageRows = this.rows;
      // A server sort can move a checked row beyond the loaded pages.
      // Keep exactly those checked ids, never an expanding selection.
      const previous = this.selectionQuery;
      if (previous?.filters !== query.filters || previous.range !== query.range)
        this.sortedOffPage.clear();
      else if (previous.sort.join() !== query.sort.join())
        this.sortedOffPage = new Set(this.selection.selectedIds);
      if (pager.ready && !pager.hasMore) this.sortedOffPage.clear();
      for (const row of this.pageRows) this.sortedOffPage.delete(row.id);
      const retained = this.selection.selectedItems.filter((row) =>
        this.sortedOffPage.has(row.id)
      );
      this.selectionQuery = query;
      this.selection.setItems([...this.pageRows, ...retained]);
      return;
    }
    if (!this.attached || this.classicDenied) return;
    this.followQuery();
    this.pageRows = this.rows;
    // Select all, a live update and another order leave selected flows outside
    // the loaded part. They stay selected until a filter leaves them out.
    const filters = this.loadedFilters;
    const kept =
      filters === this.filterKey && filters === this.selectionFilters;
    this.selectionFilters = filters;
    const loaded = new Set(this.pageRows.map((row) => row.id));
    const elsewhere =
      kept && this.matched > this.flows.length
        ? this.selection.selectedItems.filter((row) => !loaded.has(row.id))
        : [];
    this.selection.setItems(
      this.showingFlowSnapshot || this.loadError || this.flows.length === 0
        ? []
        : [...this.pageRows, ...elsewhere]
    );
  }

  /** The Type filter's options: the presets these flows came from, plus Custom. */
  private get presetOptions(): Array<{ value: string; label: string }> {
    const seen = new Map<string, string>();
    if (this.paged) {
      seen.set('custom', 'Custom flow');
      for (const preset of this.presets) seen.set(preset.id, preset.name);
      for (const id of this.filters.presets)
        if (!seen.has(id)) seen.set(id, 'From a preset');
    }
    for (const row of this.pageRows) {
      if (!seen.has(row.presetValue))
        seen.set(row.presetValue, row.presetLabel);
    }
    const { presetNames } = this;
    for (const [id, label] of this.flowTypes)
      if (!seen.has(id)) seen.set(id, presetNames[id] ?? label);
    return [...seen.entries()]
      .map(([value, label]) => ({ value, label }))
      .sort((a, b) => {
        // "Custom flow" last: it is the absence of a preset, not a preset.
        if (a.value === 'custom') return 1;
        if (b.value === 'custom') return -1;
        return a.label.localeCompare(b.label);
      });
  }

  private get resultsLabel(): string {
    if (this.isLoading) return '';
    if (this.hasPartialFlowSnapshot)
      return `${this.flows.length} shown · ${this.flows.length} saved of ${this.flowSnapshotTotal} flows`;
    if (this.showingFlowSnapshot) return countFlows(this.flows.length);
    return this.matched === this.accountFlows
      ? countFlows(this.matched)
      : `${this.matched} of ${countFlows(this.accountFlows)}`;
  }

  /**
   * The new list writes status, type and range into its address as they
   * change, keeping every other parameter and the anchor. Replace, not push:
   * Back leaves the list rather than stepping through each filter.
   */
  protected updated(changed: PropertyValues): void {
    super.updated(changed);
    // The new frame draws its heading in the route skeleton, not view-header,
    // so name the tab here on every render while the list is on screen. A
    // render after leaving the page must not take the tab back.
    if (
      this.paged &&
      this.isConnected &&
      /^\/console\/flows\/?$/.test(location.pathname) &&
      document.title !== pageTitle('Flows')
    )
      document.title = pageTitle('Flows');
    if (
      this.paged &&
      (changed.has('filters') || changed.has('range')) &&
      /^\/console\/flows\/?$/.test(location.pathname)
    )
      replaceListFilters(filterAddress(this.filters, this.range));
  }

  private get hasActiveFilters(): boolean {
    return Boolean(
      this.filters.query ||
      this.filters.presets.length ||
      this.filters.statuses.length
    );
  }

  // --- Row actions ---

  /**
   * What this flow offers, from the one registry the flow page reads
   * (`src/actions/flow-actions.ts`).
   */
  private getRowActions(row: FlowListRow): ResourceAction[] {
    if (this.showingFlowSnapshot) return [];
    const actions = actionsFor('flow', flowActionResource(row), {
      includeOpen: true,
      busy: this.triggeringFlowId === row.id,
      onRun: () => void this.triggerRun(row),
      onToggleEnabled: () => void this.toggleFlowEnabled(row),
      onDelete: () => void this.deleteFlowHandler(row),
      onRetire: this.paged
        ? () => this.openLifecycle('retire', [row])
        : undefined,
      onRestore: this.paged
        ? () => this.openLifecycle('restore', [row])
        : undefined,
    }).filter((action) => this.permitted(action.id));
    if (!this.paged) return actions;
    if (this.paged.shared(row.source))
      return actions.filter(({ id }) => id === 'open');
    if (!row.source.is_preset) return actions;
    const preset = actions.filter(({ id }) =>
      ['open', 'edit', 'delete', 'restore'].includes(id)
    );
    if (row.status !== 'retired' && this.paged.can('create_flows'))
      preset.splice(1, 0, {
        id: 'use-preset',
        label: 'Use preset',
        icon: 'plus',
        href: '/console/flows/new?preset_id=' + encodeURIComponent(row.id),
      });
    return preset;
  }

  private permitted(id: string): boolean {
    if (!this.paged || id === 'open') return true;
    return this.paged.can(
      id === 'delete'
        ? 'delete_flows'
        : id === 'run-now'
          ? 'execute_flows'
          : 'edit_flows'
    );
  }

  private async triggerRun(row: FlowListRow) {
    if (
      !this.permitted('run-now') ||
      this.triggeringFlowId === row.id ||
      !manualStartAllowed(row.source)
    )
      return;
    if (
      row.source.agent_type === 'mcp_code' &&
      !Number.isSafeInteger(row.source.revision)
    ) {
      Router.go(consoleHref(row.detailUrl));
      return;
    }
    const connection = this.connection;
    this.triggeringFlowId = row.id;
    try {
      const execution =
        row.source.agent_type === 'mcp_code'
          ? await triggerFlowExecution(row.id, undefined, {
              noReplay: true,
              revision: row.source.revision,
            })
          : await triggerFlowExecution(row.id);
      if (connection !== this.connection) return;
      this.paged?.invalidate();
      Router.go(consoleHref(`/console/flows/executions/${execution.id}`));
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not start the flow. Try again.',
        'danger'
      );
    } finally {
      if (connection === this.connection && this.triggeringFlowId === row.id)
        this.triggeringFlowId = null;
    }
  }

  private async toggleFlowEnabled(row: FlowListRow) {
    if (this.paged) {
      await this.paged.toggle(row);
      return;
    }
    const next = row.status === 'paused';
    try {
      const scope = getConsoleSnapshotScope(['view_flows']);
      const updated = await updateFlow(row.id, { is_enabled: next });
      this.invalidateFlowSnapshots(scope);
      this.flows = this.flows.map((flow) =>
        flow.id === row.id
          ? {
              ...flow,
              ...(updated && typeof updated === 'object' ? updated : {}),
              execution_stats: flow.execution_stats,
              is_enabled: next,
            }
          : flow
      );
      this.reloadRows();
      showToast(
        next ? `${row.name} resumed` : `${row.name} paused`,
        next ? 'success' : 'neutral'
      );
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not update the flow. Try again.',
        'danger'
      );
    }
  }

  /**
   * The server reviews every selected ID and lists ineligible rows separately.
   * Delete and the classic bar still require every row to offer the action.
   */
  private get bulkActions(): BulkAction[] {
    const picked = this.selection.selectedItems;
    if (!picked.length) return [];
    let actions: ResourceAction[];
    if (this.paged) {
      const { pager } = this.paged;
      if (
        !pager.ready ||
        pager.pageFailed ||
        picked.some((row) => this.paged!.busy(row.id))
      )
        return [];
      const sets = picked.map((row) => this.getRowActions(row));
      // The same lifecycle actions as the grouped bar, whatever the rows'
      // current state: the review dialog says which of them would change.
      // A selection of only shared flows stays read-only, as in their row
      // menus; the review leaves shared flows and saved presets unchanged.
      const editable =
        this.permitted('pause') &&
        picked.some((row) => !this.paged!.shared(row.source));
      // Retired flows are only ever restored, as in a retired group.
      const retired = picked.every((row) => !!row.source.retired_at);
      actions = editable && !retired ? [...FLAT_LIFECYCLE] : [];
      if (picked.some((row) => row.source.agent_type === 'mcp_code')) {
        actions = actions.filter(({ id }) => id !== 'pause' && id !== 'resume');
      }
      const restore = sets
        .flat()
        .find(({ id, disabled }) => id === 'restore' && !disabled);
      if (editable && restore) actions.push(restore);
      const remove = intersectActions(sets).find(({ id }) => id === 'delete');
      if (remove) actions.push(remove);
    } else {
      // The rows on screen do not answer the filters above them yet.
      if (this.loadedFilters !== this.filterKey) return [];
      const sets = picked.map((row) =>
        actionsFor('flow', flowActionResource(row), {
          onToggleEnabled: () => {},
          onDelete: () => {},
        })
      );
      actions = intersectActions(sets).filter(
        ({ id }) => id in FLOW_BULK_ACTION_IDS
      );
    }
    return actions.map(({ id, label, icon, variant }) => ({
      id,
      label,
      icon,
      variant: (id === 'pause' ? 'warning' : variant) as BulkAction['variant'],
    }));
  }

  /**
   * Freeze the selected flows and revisions before any lifecycle change.
   */
  private openLifecycle(
    action: Exclude<WorkAction, 'stop'>,
    rows: FlowListRow[],
    bulk = false
  ): void {
    const dialog = this.renderRoot.querySelector<WorkSelectionDialog>(
      'work-selection-dialog.flat'
    );
    const paged = this.paged;
    if (!dialog || !rows.length || !paged) return;
    const { filters, range } = this.query;
    const ids = rows.map((row) => row.id);
    dialog.open({
      ...selectedFlowReview(action, rows),
      isCurrent: () =>
        this.isConnected &&
        this.paged === paged &&
        !this.groupBy &&
        paged.can('edit_flows') &&
        filters === this.filters &&
        range === this.range &&
        (!bulk ||
          (ids.length === this.selection.count &&
            ids.every((id) => this.selection.isSelected(id)))),
      done: (progress) => {
        if (!progress.counts.applied) return;
        this.selection.clear();
        this.invalidateGrouped();
        this.paged?.invalidate();
      },
    });
  }

  private invalidateGrouped(): void {
    this.consoleSession?.cache.invalidate(...FLOW_GROUP_RESOURCES);
  }

  private get groupedFilters(): GroupedFlowFilters {
    const { query, presets, statuses } = this.filters;
    const one = statuses.length === 1 ? statuses[0] : undefined;
    const state = one === 'paused' || one === 'retired' ? one : undefined;
    return {
      search: query.trim() || undefined,
      type: presets,
      state,
      status: state ? undefined : statuses,
      stats_since: this.paged?.groupSince,
    };
  }

  private setGrouping(
    value: FlowGroupBy | '',
    how: 'chosen' | 'address' | 'default' = 'chosen'
  ): void {
    // A different grouping partitions the same count. A cache hit can leave
    // both numbers unchanged, so there may be no new count event.
    if (value === this.groupBy) return;
    const shown = this.groupBy;
    this.groupBy = value;
    if (!value) this.groupCount = undefined;
    this.selection.clear();
    if (how !== 'chosen') return;
    try {
      localStorage.setItem(GROUPING_KEY, value || 'none');
    } catch {
      // Private mode: the choice lasts for this visit.
    }
    // The address names the view, so it can be shared and Back undoes it.
    // The entry being left records what it showed before the new one.
    const url = new URL(location.href);
    if (!addressGrouping(url.search)) {
      const before = new URL(url);
      before.searchParams.set('group', shown || 'none');
      history.replaceState(history.state, '', before);
    }
    url.searchParams.set('group', value || 'none');
    history.pushState(history.state, '', url);
  }

  /** "Grouped by preset", said beside the count as in the design. */
  private get groupNote(): string {
    const label = FLOW_GROUPINGS.find(([by]) => by === this.groupBy)?.[1];
    return label ? 'Grouped by ' + label.toLowerCase() : '';
  }

  private readonly onGroupingPop = (): void => {
    // Only an entry that names a grouping changes it; leaving the list for
    // another page names none.
    const named = addressGrouping();
    if (!named) return;
    this.setGrouping(named === 'none' ? '' : named, 'address');
    if (!/^\/console\/flows\/?$/.test(location.pathname)) return;
    const filters = addressFilters();
    this.filters = {
      ...this.filters,
      statuses: filters.statuses ?? [],
      presets: filters.presets ?? [],
    };
    this.range = filters.range ?? 'month';
  };

  /**
   * A large account opens grouped by preset, once its count is known, unless
   * the address or the person already chose a view. The choice is not saved.
   */
  private applyLargeDefault(total: number | undefined): void {
    if (
      this.groupBy ||
      this.defaultApplied ||
      total === undefined ||
      addressGrouping() ||
      savedGrouping()
    )
      return;
    this.defaultApplied = true;
    if (
      total >= LARGE_FLOW_ACCOUNT &&
      !this.hasActiveFilters &&
      this.range === 'month'
    )
      this.setGrouping('preset', 'default');
  }
  private defaultApplied = false;

  private renderGroupSelect(): unknown {
    return html`<sl-select
      class="group-filter"
      size="small"
      label="Group flows"
      .value=${this.groupBy || 'none'}
      @sl-change=${(event: Event) => {
        const value = (event.target as HTMLElement & { value: string }).value;
        this.setGrouping(value === 'none' ? '' : (value as FlowGroupBy));
      }}
    >
      <sl-option value="none">No grouping</sl-option>
      ${FLOW_GROUPINGS.map(
        ([by, label]) =>
          html`<sl-option value=${by}
            >Group by ${label.toLowerCase()}</sl-option
          >`
      )}
    </sl-select>`;
  }

  private renderSelectCheckbox(row: FlowListRow) {
    return html`<list-select-checkbox
      item-id=${row.id}
      label=${`Select ${row.name}`}
      ?checked=${this.selection.isSelected(row.id)}
      ?disabled=${this.showingFlowSnapshot || this.selection.busy}
      @selection-toggle=${this.selection.handleToggleEvent}
    ></list-select-checkbox>`;
  }

  /**
   * The bulk bar, docked in the toolbar's row: always rendered, visible only
   * while something is selected, so picking a flow never moves the table.
   */
  private renderBulkBar() {
    return html`<list-bulk-bar
      slot="bulk"
      docked
      label="Flow bulk actions"
      .count=${this.selection.count}
      .total=${this.selection.total}
      ?selecting-all=${this.selection.selectingAll}
      .actions=${this.bulkActions}
      .running=${this.selection.running}
      .progressDone=${this.selection.progressDone}
      .progressTotal=${this.selection.progressTotal}
      @bulk-action=${(event: CustomEvent) =>
        void this.handleBulkAction(event.detail.id)}
      @selection-select-all=${() => void this.selection.selectAll()}
      @selection-clear=${() => this.selection.clear()}
    ></list-bulk-bar>`;
  }

  private async handleBulkAction(actionId: string): Promise<void> {
    if (!this.bulkActions.some((action) => action.id === actionId)) return;
    if (
      this.paged &&
      (actionId === 'retire' ||
        actionId === 'restore' ||
        actionId === 'pause' ||
        actionId === 'resume')
    ) {
      this.openLifecycle(actionId, this.selection.selectedItems, true);
      return;
    }
    const connection = this.connection;
    const rows = this.selection.selectedItems;
    if (rows.length === 0) return;
    const items = rows.map((row) => ({ id: row.id, name: row.name }));
    const count = `${rows.length} ${rows.length === 1 ? 'flow' : 'flows'}`;

    if (actionId === 'delete') {
      const confirmed = await confirmBulkAction({
        title: rows.length === 1 ? 'Delete flow' : 'Delete flows',
        message: `Delete ${count}?`,
        names: rows.map((row) => row.name),
        detail:
          'The flows and their triggers stop immediately. Their executions, logs and artifacts are deleted too. This cannot be undone.',
        confirmLabel: rows.length === 1 ? 'Delete flow' : 'Delete flows',
        variant: 'danger',
      });
      if (
        !confirmed ||
        connection !== this.connection ||
        this.paged?.allowed === false
      )
        return;
      const scope = getConsoleSnapshotScope(['view_flows']);
      const result = await this.selection.run(
        'delete',
        items,
        (item) => {
          if (connection !== this.connection || !this.permitted('delete'))
            throw new Error('Access changed.');
          return deleteFlow(item.id);
        },
        { verb: 'delete', verbPast: 'deleted', noun: 'flow' }
      );
      const deleted = new Set(result.succeeded.map((item) => item.id));
      if (deleted.size) {
        this.invalidateFlowSnapshots(scope);
        this.paged?.invalidate();
      }
      this.dropDeleted(deleted);
      return;
    }

    const enable = actionId === 'resume';
    const title = enable
      ? rows.length === 1
        ? 'Resume flow'
        : 'Resume flows'
      : rows.length === 1
        ? 'Pause flow'
        : 'Pause flows';
    // Pause and resume confirm too, like the agents list: moving twelve flows
    // is one keystroke away and the dialog is the only place the count and the
    // names are spelled out.
    const confirmed = await confirmBulkAction({
      title,
      message: `${enable ? 'Resume' : 'Pause'} ${count}?`,
      names: rows.map((row) => row.name),
      detail: enable
        ? 'Their triggers start firing again. Nothing runs until the next event.'
        : 'Their triggers stop firing. Runs already in flight finish.',
      confirmLabel: title,
      variant: 'primary',
    });
    if (
      !confirmed ||
      connection !== this.connection ||
      this.paged?.allowed === false
    )
      return;

    const scope = getConsoleSnapshotScope(['view_flows']);
    const result = await this.selection.run(
      actionId,
      items,
      async (item) => {
        if (connection !== this.connection || !this.permitted(actionId))
          throw new Error('Access changed.');
        await updateFlow(item.id, { is_enabled: enable });
        if (connection !== this.connection) return;
        this.flows = this.flows.map((flow) =>
          flow.id === item.id ? { ...flow, is_enabled: enable } : flow
        );
      },
      {
        verb: enable ? 'resume' : 'pause',
        verbPast: enable ? 'resumed' : 'paused',
        noun: 'flow',
      }
    );
    if (result.succeeded.length) {
      this.invalidateFlowSnapshots(scope);
      this.paged?.invalidate();
      this.reloadRows();
    }
  }

  private dropDeleted(deleted: ReadonlySet<string>): void {
    if (!deleted.size) return;
    this.flows = this.flows.filter((flow) => !deleted.has(flow.id));
    if (this.paged) return;
    this.matched = Math.max(this.flows.length, this.matched - deleted.size);
    this.accountFlows = Math.max(0, this.accountFlows - deleted.size);
    // Everything loaded is gone, but there are more flows to show.
    if (!this.flows.length && this.matched) this.isLoading = true;
    this.reloadRows();
  }

  async deleteFlowHandler(row: FlowListRow) {
    const connection = this.connection;
    if (!this.permitted('delete')) return;
    const confirmed = await confirmDialog({
      title: 'Delete flow',
      message: `Delete "${row.name}"?`,
      detail:
        'The flow and its trigger stop immediately. Its executions, logs and artifacts are deleted too. This cannot be undone.',
      confirmLabel: 'Delete flow',
      variant: 'danger',
    });
    if (
      !confirmed ||
      connection !== this.connection ||
      this.paged?.allowed === false
    )
      return;

    try {
      const scope = getConsoleSnapshotScope(['view_flows']);
      await deleteFlow(row.id);
      this.paged?.invalidate();
      this.invalidateFlowSnapshots(scope);
      this.dropDeleted(new Set([row.id]));
      showToast(`${row.name} deleted`, 'success');
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not delete the flow. Try again.',
        'danger'
      );
    }
  }

  private get phone(): boolean {
    return this.paneWidth < 620 || innerWidth < 768;
  }

  private pagedColumns(): Array<ListColumn<FlowListRow>> {
    const order = [
      'flow',
      'status',
      'last_run',
      'trigger',
      'runs',
      'failed',
      'tokens',
      'cost',
    ];
    // Keep details reachable when there is no room for all eight columns.
    const all = this.availableColumns;
    const ids =
      this.phone || this.currentView === 'cards'
        ? order.slice(0, 4)
        : order
            .filter(
              (id) =>
                all.some((column) => column.id === id) &&
                this.table.isVisible(id)
            )
            .slice(
              0,
              this.paneWidth >= 940
                ? 8
                : this.paneWidth >= 850
                  ? 6
                  : this.paneWidth >= 700
                    ? 4
                    : 3
            );
    return ids.map((id) => all.find((column) => column.id === id)!);
  }

  private renderPaged(paged: PagedFlows): unknown {
    const inFlight = this.visibleActiveExecutions;
    const pager = paged.pager;
    const empty = pager.ready && !this.pageRows.length;
    const cards = this.phone ? this.phoneCards : this.currentView === 'cards';
    const columns = this.pagedColumns();
    const widths: Record<string, string> = {
      flow: 'minmax(0, 2.4fr)',
      trigger: 'minmax(0, 1fr)',
      status: '6rem',
      last_run: 'minmax(0, 1.4fr)',
    };
    const grid = [
      'var(--hit)',
      ...columns.map((column) => {
        const size = this.table.widthOfColumn(column.id);
        return size
          ? `minmax(0, ${size / 100}fr)`
          : widths[column.id] || '5.25rem';
      }),
      'var(--hit)',
    ].join(' ');
    const shape = flowsRoute(this.consoleSession!);
    const warmDecision = (event: Event): void => {
      const link = event
        .composedPath()
        .find(
          (node): node is HTMLElement =>
            node instanceof HTMLElement && node.hasAttribute('href')
        );
      const href = link?.getAttribute('href');
      if (
        !this.consoleSession ||
        !hasPermission(this.consoleSession.permissions, 'view_flows') ||
        (href !== '/console/flows/proposals' &&
          href !== '/console/flows/settings')
      )
        return;
      const cache = this.consoleSession.cache;
      void import('./flow-decisions')
        .then(({ warmDecisions }) =>
          warmDecisions(cache, href.endsWith('/settings'))
        )
        .catch(() => undefined);
    };
    const sort = this.query.sort[0];
    const detail = this.pageRows.find((row) => row.id === this.detailId);
    const grouped = this.groupBy !== '';
    // Keep the shared loading rows until the initial layout is known. A
    // delayed or failed count must never hide an available page or an error.
    const choosing =
      !grouped &&
      !this.defaultApplied &&
      (!pager.ready || (pager.partial && !pager.count)) &&
      !pager.pageFailed &&
      !pager.countFailed;
    // The outlet already reserves the toolbar and rows. Avoid building a
    // hidden filter form and flat table headers before the layout decision.
    const flat = !grouped && !choosing;
    const headers = flat ? renderListHeaders(this.table) : [];
    const headerIds = flat ? this.table.headers.map((h) => h.column.id) : [];
    return html`<console-route-skeleton
        class="paged"
        ?flat=${flat}
        @focusin=${warmDecision}
        @pointerover=${warmDecision}
        .shape=${{ ...shape, columns: choosing ? shape.columns : undefined, tools: undefined, filters: [] }}
        .busy=${grouped ? !this.groupCount : !pager.ready && !pager.pageFailed}
        .empty=${grouped ? false : empty && !this.hasActiveFilters}
        .count=${grouped ? this.groupCount : pager.count}
      >
        <div class="page-actions" slot="actions">
          ${shape.tools
            ?.filter((link) => !PAGE_MORE.includes(link.label))
            .map(
              (link) =>
                html`<sl-button
                  size="small"
                  @pointerdown=${pressConsoleLink}
                  @pointerenter=${link.href.includes('setup=reviews') ? paged.warmRow : nothing}
                  @focus=${link.href.includes('setup=reviews') ? paged.warmRow : nothing}
                  href=${consoleHref(link.href)}
                  >${link.label}</sl-button
                >`
            )}
        </div>
        <div
          slot="filters"
          class="flow-tools"
          ?hidden=${choosing}
          ?data-folded=${this.phone && !this.filterPanel}
        >
          ${choosing ? nothing : this.renderToolbar()}
          <div class="page-links" ?hidden=${this.selection.count > 0}>
            ${
              // The menu in the row says it already, where the row has it.
              grouped && this.paneWidth < 920
                ? html`<span class="group-note">${this.groupNote}</span>`
                : nothing
            }
            ${pinControl('flows', { group: this.groupBy || 'none', status: this.filters.statuses, preset: this.filters.presets, range: this.range, sort: this.query.sort, view: this.currentView })}
            ${this.renderPageMore(shape.tools ?? [])}
          </div>
          ${disclose(
            this.paneWidth < 920 && this.filterPanel && !this.selection.count,
            () =>
              html`<div class="extra-filters">
                ${this.renderFilters()}
                ${
                  this.phone
                    ? html`<sl-button
                        size="small"
                        @click=${() => {
                          this.phoneCards = !this.phoneCards;
                        }}
                        >${cards ? 'List' : 'Cards'}</sl-button
                      >`
                    : nothing
                }
              </div>`
          )}
          ${
            flat && (this.phone || cards || this.paneWidth < 940)
              ? html` <label class="flow-sort"
                  >Sort by
                  <select
                    .value=${sort}
                    @change=${(event: Event) => {
                      const key = (event.target as HTMLSelectElement).value;
                      this.table.setSorting([
                        {
                          id: key.replace(/^-/, ''),
                          desc: key.startsWith('-'),
                        },
                      ]);
                    }}
                  >
                    ${this.availableColumns.map(
                      (column) =>
                        html` <option
                            value=${column.id}
                            ?selected=${sort === column.id}
                          >
                            ${column.pickerLabel || column.header} ↑
                          </option>
                          <option
                            value=${'-' + column.id}
                            ?selected=${sort === '-' + column.id}
                          >
                            ${column.pickerLabel || column.header} ↓
                          </option>`
                    )}
                  </select>
                </label>`
              : nothing
          }
        </div>
        ${grouped ? nothing : paged.notice()}
        ${
          inFlight.length
            ? html`<div class="active-executions">
                <h2>In flight</h2>
                <div class="executions-list">
                  ${inFlight.slice(0, 5).map((exec) => this.renderExecutionItem(exec))}
                </div>
              </div>`
            : nothing
        }
        ${
          grouped
            ? html`<console-flow-groups
                .session=${this.consoleSession}
                .visit=${paged.groupVisit}
                .range=${this.range}
                .by=${this.groupBy as FlowGroupBy}
                .filters=${this.groupedFilters}
                .triggerLabel=${(flow: FlowItem) =>
                  flow.trigger_event_source === 'manual'
                    ? 'Manual'
                    : flowTriggerSummary(
                        flow as unknown as Flow,
                        this.trackerNames
                      ).label}
                @flow-count=${(
                  event: CustomEvent<ConsoleCount | undefined>
                ) => {
                  this.groupCount = event.detail;
                }}
                @flows-changed=${() => this.paged?.invalidate()}
                @clear-filters=${() => {
                  this.filters = { ...EMPTY_FLOW_FILTERS };
                }}
              ></console-flow-groups>`
            : choosing
              ? nothing
              : empty
                ? this.hasActiveFilters
                  ? html`<p>No matching flows.</p>
                      <sl-button
                        @click=${() => {
                          this.filters = { ...EMPTY_FLOW_FILTERS };
                        }}
                        >Clear filters</sl-button
                      >`
                  : html`<h2>No flows yet</h2>
                      <p>Flows run agents when an event happens.</p>`
                : pager.ready || !pager.pageFailed
                  ? html` <flow-windowed-list
                      style=${'--flow-columns:' + grid}
                      .loading=${!pager.ready}
                      .phone=${this.phone}
                      .cards=${cards}
                      .compact=${this.table.density === 'compact'}
                      .count=${pager.count}
                      .rows=${this.pageRows}
                      .header=${html`
                        <th class="check" scope="col">
                          <list-select-checkbox
                            label="Select loaded flows"
                            ?checked=${this.selection.allSelected}
                            ?indeterminate=${this.selection.someSelected}
                            ?disabled=${this.selection.busy || !this.selection.order.length}
                            @selection-toggle=${this.selection.handleToggleEvent}
                          ></list-select-checkbox>
                        </th>
                        ${columns.map((column) => headers[headerIds.indexOf(column.id)])}
                        <th scope="col" class="action">
                          ${renderHeaderColumnPicker(this.table)}
                        </th>
                      `}
                      .activate=${(row: FlowListRow, event: MouseEvent | KeyboardEvent) => this.handleRowClick(event, row)}
                      .select=${(id: string, range: boolean) => this.selection.toggle(id, range)}
                      .selected=${(id: string) => this.selection.isSelected(id)}
                      .present=${(row: FlowListRow) => this.presentFlow(row, paged, columns, cards)}
                      .more=${pager.hasMore}
                      .fetching=${pager.loading}
                      @load-more=${() => pager.loadMore()}
                    ></flow-windowed-list>`
                  : nothing
        }
      </console-route-skeleton>
      ${paged.renderPause()}
      <work-selection-dialog class="flat"></work-selection-dialog>
      ${
        this.presetDialog
          ? html`<sl-dialog
              class="preset-dialog"
              label="Presets"
              open
              @sl-after-hide=${(event: Event) => {
                if (event.target !== event.currentTarget) return;
                this.presetDialog = false;
                const back = this.presetReturn;
                this.presetReturn = null;
                if (back?.isConnected) {
                  back.scrollIntoView({ block: 'nearest' });
                  back.focus();
                }
              }}
            >
              ${
                this.presetsFailed
                  ? html`<p role="alert">Could not load presets.</p>
                      <sl-button @click=${this.ensurePresetsLoaded}
                        >Try again</sl-button
                      >`
                  : this.presetsLoading
                    ? html`<p role="status">Loading presets…</p>`
                    : this.presets.length
                      ? html`<div class="presets-grid">
                          ${this.presets.map((preset) => this.renderPresetCard(preset))}
                        </div>`
                      : html`<p>No presets available.</p>`
              }
              <sl-button
                slot="footer"
                @click=${() => this.renderRoot.querySelector<SlDialog>('.preset-dialog')?.hide()}
                >Close</sl-button
              >
            </sl-dialog>`
          : nothing
      }
      ${
        detail
          ? html`<sl-dialog
              class="flow-detail"
              label=${detail.name}
              open
              @sl-after-hide=${() => {
                this.detailId = undefined;
              }}
            >
              ${detail.description ? html`<p>${detail.description}</p>` : nothing}
              <p>${detail.presetLabel} · Last ${this.rangeLabel}</p>
              ${modelHealthMarker(detail.source)}
              ${this.renderScheduleStat(detail.source)}
              <dl>
                ${this.availableColumns.slice(1).map(
                  (column) =>
                    html`<dt>${column.pickerLabel || column.header}</dt>
                      <dd>${this.statCell(detail, column)}</dd>`
                )}
              </dl>
              <sl-button
                slot="footer"
                variant="primary"
                href=${detail.detailUrl}
                >Open flow</sl-button
              >
            </sl-dialog>`
          : nothing
      }
      ${
        this.expandedDescription
          ? html`<sl-dialog
              open
              label=${this.expandedDescription.title}
              @sl-after-hide=${() => {
                this.expandedDescription = null;
              }}
            >
              <p
                style="white-space:pre-wrap"
                .textContent=${this.expandedDescription.description}
              ></p>
            </sl-dialog>`
          : nothing
      }`;
  }

  private statCell(row: FlowListRow, column: ListColumn<FlowListRow>): unknown {
    if (this.paged?.shared(row.source)) {
      if (column.id === 'last_run') return 'Last run unavailable';
      if (column.numeric) return '—';
    }
    if (!row.countsFromServer && column.numeric) return '—';
    if (
      this.paged?.pager.partial &&
      !this.paged.pager.pageFailed &&
      row.runs &&
      (column.id === 'tokens' || column.id === 'cost')
    )
      return pendingCell();
    if (column.id === 'last_run' && !row.lastRun && !row.lastRunAt)
      return row.source.execution_stats?.total_execs === 0
        ? 'Never run'
        : 'Last run unavailable';
    return column.cell(row);
  }

  private presentFlow(
    row: FlowListRow,
    paged: PagedFlows,
    columns: Array<ListColumn<FlowListRow>>,
    cards: boolean
  ) {
    const pending = paged.pendingState(row.id);
    const busy =
      paged.busy(row.id) ||
      this.selection.busy ||
      this.triggeringFlowId === row.id;
    const actions = this.getRowActions(row);
    return {
      id: row.id,
      name: row.name,
      href: row.detailUrl,
      facts: [
        html`<td class="check">${this.renderSelectCheckbox(row)}</td>`,
        ...columns.map((column) => {
          switch (column.id) {
            case 'flow':
              return html`<td class="name">
                <a
                  href=${row.detailUrl}
                  title=${row.name}
                  @pointerdown=${pressConsoleLink}
                  @click=${(event: MouseEvent) => paged.rememberRow(row.id, event)}
                  @pointerenter=${paged.warmRow}
                  @focus=${paged.warmRow}
                  >${shortName(row.name)}</a
                >
                <div class="sub">${row.presetLabel}</div>
                ${modelHealthMarker(row.source)}
              </td>`;
            case 'status':
              return html`<td class="state">
                ${pending === undefined ? column.cell(row) : html`<sl-badge class="status-chip" pill variant="neutral">${pending ? 'Resuming…' : 'Pausing…'}</sl-badge>`}
              </td>`;
            case 'trigger': {
              const label =
                row.source.is_preset || paged.shared(row.source)
                  ? row.presetLabel
                  : 'Trigger';
              return html`<td class="trigger" title=${row.triggerTitle}>
                ${this.phone ? label + ' · ' : ''}${row.triggerLabel}
              </td>`;
            }
            default:
              return html`<td
                class=${column.numeric ? 'numeric' : 'last'}
                title=${column.cellTitle?.(row) || nothing}
              >
                ${this.statCell(row, column)}
              </td>`;
          }
        }),
        html`<td class="action">
          <sl-dropdown hoist placement="bottom-end" distance="8">
            <button
              type="button"
              slot="trigger"
              aria-label=${'Actions for ' + row.name}
            >
              •••
            </button>
            <sl-menu
              @sl-select=${(event: CustomEvent) => {
                const id = event.detail.item.value;
                if (id === 'details') {
                  this.detailId = row.id;
                  return;
                }
                const action = actions.find((a) => a.id === id);
                if (
                  !action ||
                  action.disabled ||
                  (busy && !action.href) ||
                  !paged.allowed
                )
                  return;
                if (action.href) Router.go(action.href);
                else action.onClick?.();
              }}
            >
              ${actions.map(
                (action) =>
                  html` ${action.id === 'open' ? html`<sl-menu-item value="details"><sl-icon name="info-circle" slot="prefix"></sl-icon>Details</sl-menu-item>` : nothing}
                    ${action.separated ? html`<sl-divider></sl-divider>` : nothing}
                    <sl-menu-item
                      value=${action.id}
                      ?disabled=${action.disabled || (!action.href && busy)}
                      title=${action.tooltip || nothing}
                      aria-description=${action.tooltip || nothing}
                      class=${action.id === 'delete' ? 'danger-item' : ''}
                    >
                      <sl-icon
                        name=${action.icon || 'arrow-right'}
                        slot="prefix"
                      ></sl-icon
                      >${action.label}</sl-menu-item
                    >`
              )}
            </sl-menu>
          </sl-dropdown>
        </td>`,
        cards
          ? html`<td class="summary">
              ${row.description ? this.renderFlowDescription(row.name, row.description) : nothing}
              <div class="metadata">
                ${this.phone ? nothing : row.triggerLabel}
                ${this.renderScheduleStat(row.source)}
                ${this.availableColumns.filter((c) => c.numeric).map((column) => html`<span>${column.header} ${this.statCell(row, column)}</span>`)}
                ${row.source.execution_stats?.running_execs ? html`<span>${row.source.execution_stats.running_execs} running</span>` : nothing}
              </div>
            </td>`
          : nothing,
      ],
    };
  }

  // --- Rendering ---

  render() {
    // The routed leaf awaits the shell session. Lit can render in that gap,
    // building a classic toolbar only to discard it on the next microtask.
    if (!this.attached && flowListSession()?.enabled) return nothing;
    if (this.classicDenied || (this.paged && !this.paged.allowed))
      return html`<p role="alert">
        Access to flows is unavailable. Ask an admin for access.
      </p>`;
    if (this.paged) return this.renderPaged(this.paged);
    // Every run in flight, queued ones included: a run waiting for a worker
    // is the one an operator most often wants to see and stop, and it used
    // to be fetched and then filtered out of this section.
    const inFlight = this.visibleActiveExecutions.filter((e) =>
      RUNNING_STATUSES.has(e.status)
    );

    return html`
      ${this.renderViewHeader()}
      <div class="column-layout extra-wide">
        <div class="main-column">
          ${
            this.flowRowsRange &&
            this.flowRowsRange !== this.range &&
            this.flows.length
              ? html`<p role="status">
                  ${
                    this.loadError
                      ? `Showing ${this.labelForRange(this.flowRowsRange)}. Could not refresh ${this.rangeLabel}.`
                      : `Showing ${this.labelForRange(this.flowRowsRange)} while ${this.rangeLabel} loads.`
                  }
                </p>`
              : this.showingFlowSnapshot
                ? html`<p role="status">
                    ${
                      this.loadError
                        ? 'Showing saved flows. Refresh failed.'
                        : 'Showing saved flows while refreshing.'
                    }
                  </p>`
                : nothing
          }
          ${
            this.showingFlowSnapshot && this.loadError
              ? html`<sl-button
                  size="small"
                  @click=${() => void this.loadData()}
                  >Try again</sl-button
                >`
              : nothing
          }
          ${
            inFlight.length > 0
              ? html`
                  <div class="active-executions">
                    <div class="section-header">
                      <h2>In flight</h2>
                    </div>
                    <div class="executions-list">
                      ${inFlight
                        .slice(0, 5)
                        .map((exec) => this.renderExecutionItem(exec))}
                    </div>
                  </div>
                `
              : nothing
          }
          ${this.isLoading || this.hasFlows ? this.renderToolbar() : nothing}
          ${
            this.isLoading
              ? html`<p role="status">
                  <sl-spinner></sl-spinner> Loading flows…
                </p>`
              : this.loadError && !this.flows.length
                ? this.renderLoadError()
                : this.hasFlows
                  ? this.effectiveView === 'list'
                    ? this.renderListView()
                    : this.renderCardsView()
                  : this.renderEmptyAccount()
          }
          ${this.isLoading ? nothing : this.renderLoadMore()}
          ${
            this.presetsFailed
              ? html`<sl-alert variant="warning" open>
                  Could not load presets.
                  <sl-button
                    size="small"
                    variant="text"
                    @click=${this.ensurePresetsLoaded}
                    >Try again</sl-button
                  >
                </sl-alert>`
              : nothing
          }
          <div ?hidden=${this.isLoading}>
            <sl-divider></sl-divider>

            <div class="section-header">
              <h2>Presets</h2>
              ${
                this.hasFlows
                  ? html`
                      <sl-button size="small" @click=${this.togglePresets}>
                        <sl-icon
                          slot="prefix"
                          name=${this.showPresets ? 'chevron-up' : 'chevron-down'}
                        ></sl-icon>
                        ${this.showPresets ? 'Hide presets' : 'Show presets'}
                      </sl-button>
                    `
                  : nothing
              }
            </div>
            ${
              this.showPresets
                ? this.presetsLoading && this.presets.length === 0
                  ? html`<div class="presets-collapsed">Loading presets…</div>`
                  : html`
                      <div class="presets-grid">
                        ${this.presets.map((preset) =>
                          this.renderPresetCard(preset)
                        )}
                      </div>
                    `
                : html`<div class="presets-collapsed">
                    Presets are hidden. Use "Show presets" to explore starter
                    Flows.
                  </div>`
            }
          </div>
        </div>
      </div>
      <sl-dialog
        label=${this.expandedDescription?.title || 'Flow description'}
        ?open=${Boolean(this.expandedDescription)}
        @sl-after-hide=${() => {
          this.expandedDescription = null;
        }}
      >
        <div style="white-space: pre-wrap; color: var(--sl-color-neutral-700);">
          ${this.expandedDescription?.description || ''}
        </div>
        <sl-button
          slot="footer"
          variant="primary"
          @click=${() => {
            this.expandedDescription = null;
          }}
        >
          Close
        </sl-button>
      </sl-dialog>
    `;
  }

  private renderViewHeader() {
    return html`
      <view-header
        headerText="Flows"
        description="Event-driven agent runs. A flow starts an agent when something happens, a new issue or a webhook, and stops it when the run completes."
        width="extra-wide"
      >
        <div slot="main-column" class="header-actions">
          ${
            isNewConsole()
              ? html`<sl-dropdown hoist>
                  <sl-button slot="trigger" aria-label="More actions">
                    <sl-icon name="three-dots"></sl-icon>
                  </sl-button>
                  <sl-menu>
                    <sl-menu-item
                      @click=${() => Router.go('/console/flows/settings')}
                    >
                      <sl-icon slot="prefix" name="gear"></sl-icon>
                      Flow settings
                    </sl-menu-item>
                  </sl-menu>
                </sl-dropdown>`
              : html`<sl-button href="/console/flows/proposals"
                  >Review proposals</sl-button
                >`
          }
          <sl-button
            href=${router.urlForPath(consoleHref('/console/flows/executions'))}
          >
            ${isNewConsole() ? 'View runs' : 'View executions'}
          </sl-button>
          ${
            isNewConsole()
              ? html`<sl-button
                  @pointerdown=${pressConsoleLink}
                  href="/console/flows/new?setup=reviews"
                  >Set up review</sl-button
                >`
              : nothing
          }
          ${
            this.hasFlows
              ? html`
                  <sl-button
                    variant="primary"
                    @click=${() => Router.go('/console/flows/new')}
                  >
                    <sl-icon slot="prefix" name="plus-lg"></sl-icon>
                    Create flow
                  </sl-button>
                `
              : nothing
          }
        </div>
      </view-header>
    `;
  }

  /**
   * Search, kind, status, the page range, the count and the view switcher, in
   * the order the agents page established so the two collections feel like one
   * product.
   */
  private renderFilters() {
    const presetOptions = this.presetOptions;
    return html`
      <sl-select
        class="preset-filter"
        size=${this.paged ? 'small' : 'medium'}
        label="Flow type"
        multiple
        clearable
        max-options-visible="1"
        placeholder="All types"
        .value=${this.filters.presets}
        @sl-show=${() => {
          void this.ensurePresetsLoaded();
          void this.loadFlowTypes();
        }}
        @sl-change=${(event: Event) => {
          const select = event.target as HTMLElement & {
            value: string | string[];
          };
          this.filters = {
            ...this.filters,
            presets: Array.isArray(select.value)
              ? [...select.value]
              : [select.value].filter(Boolean),
          };
        }}
      >
        ${repeat(
          presetOptions,
          (option) => option.value,
          (option) =>
            html`<sl-option value=${option.value}>${option.label}</sl-option>`
        )}
      </sl-select>

      <sl-select
        class="status-filter"
        size=${this.paged ? 'small' : 'medium'}
        label="Flow status"
        multiple
        clearable
        max-options-visible="1"
        placeholder="Any status"
        .value=${this.filters.statuses}
        @sl-change=${(event: Event) => {
          const select = event.target as HTMLElement & {
            value: string | string[];
          };
          const values = Array.isArray(select.value)
            ? select.value
            : [select.value].filter(Boolean);
          this.filters = {
            ...this.filters,
            statuses: values as FlowStatusFilter[],
          };
        }}
      >
        <sl-option value="enabled">Enabled</sl-option>
        <sl-option value="paused">Paused</sl-option>
        <sl-option value="draft">Draft</sl-option>
        ${
          this.paged
            ? html`<sl-option value="scheduled">Scheduled</sl-option
                ><sl-option value="retired">Retired</sl-option>`
            : nothing
        }
        <!-- The count behind this is the page range, like the Failed
               column, so the option says which window it means. -->
        <sl-option value="failing"
          >Failed in the last ${this.rangeLabel}</sl-option
        >
      </sl-select>

      <time-range-select
        size=${this.paged ? 'small' : 'medium'}
        ariaLabel="Flows time range"
        .value=${this.range}
        .options=${[
          { value: 'day', label: '24h' },
          { value: 'week', label: '7d' },
          { value: 'month', label: '30d' },
          { value: 'year', label: '1y' },
        ]}
        @range-change=${(event: CustomEvent) => {
          this.range = event.detail.value as FlowRange;
          if (this.paged) return;
          if (this.isLoading) void this.loadData();
          else void this.loadRangeStats();
        }}
      ></time-range-select>
      ${this.paged ? this.renderGroupSelect() : nothing}
    `;
  }

  /**
   * The header keeps Set up review and New flow, as in the design. The rest
   * sits in one More menu by the filters. Presets opens over the page and
   * returns focus to More when it closes.
   */
  private renderPageMore(tools: readonly { label: string; href: string }[]) {
    const links = tools.filter((link) => PAGE_MORE.includes(link.label));
    return html`<sl-dropdown
      class="page-more"
      placement="bottom-start"
      hoist
      @sl-select=${(event: CustomEvent<{ item: { value: string } }>) => {
        const value = event.detail.item.value;
        if (value === 'presets') {
          this.presetReturn = (
            event.currentTarget as HTMLElement
          ).querySelector('sl-button[slot="trigger"]');
          this.presetDialog = true;
          void this.ensurePresetsLoaded();
          return;
        }
        Router.go(consoleHref(value));
      }}
    >
      <sl-button slot="trigger" size="small" caret>More</sl-button>
      <sl-menu>
        <sl-menu-item value="presets">Presets</sl-menu-item>
        ${links.map(
          (link) =>
            html`<sl-menu-item value=${link.href}>${link.label}</sl-menu-item>`
        )}
      </sl-menu>
    </sl-dropdown>`;
  }

  /** Where focus goes when the Presets dialog closes. */
  private presetReturn: HTMLElement | null = null;

  private renderToolbar() {
    return html`
      <list-toolbar
        ?compact=${!!this.paged}
        .search=${this.filters.query}
        searchPlaceholder="Search flows"
        toggleLabel="Flows view"
        .view=${this.currentView}
        .views=${this.paged && (this.phone || this.groupBy) ? [] : ['list', 'cards']}
        ?selecting=${this.selection.count > 0}
        @search-change=${this.handleSearchChange}
        @view-change=${this.handleViewChange}
      >
        ${
          this.paged && this.paneWidth < 920
            ? html`<sl-button
                size="small"
                aria-expanded=${this.filterPanel}
                @click=${() => {
                  this.filterPanel = !this.filterPanel;
                }}
              >
                Filters${this.filters.presets.length + this.filters.statuses.length ? ' •' : ''}</sl-button
              >`
            : this.renderFilters()
        }
        ${this.paged ? nothing : html` <span slot="count">${this.isLoading ? '' : this.resultsLabel}</span>`}
        ${this.renderBulkBar()}
      </list-toolbar>
    `;
  }

  /**
   * What follows the last flow while the server has more. It keeps its
   * height, so the page does not jump as loading starts and ends.
   */
  private renderLoadMore() {
    if (!this.hasMoreFlows || !this.flows.length) return nothing;
    return html`<div class="load-more">
      ${this.loadingMoreFlows ? html`<sl-spinner aria-hidden="true"></sl-spinner>` : nothing}
      <span role="status"
        >${
          this.moreFlowsFailed
            ? 'Could not load more flows.'
            : this.loadingMoreFlows
              ? 'Loading more flows…'
              : nothing
        }</span
      >
      ${
        this.moreFlowsFailed
          ? html`<sl-button size="small" @click=${this.loadMoreFlows}
              >Try again</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  private renderListView() {
    if (this.visibleRows.length === 0) {
      return html`<sl-card class="table-card"
        ><table-state
          class="empty-state"
          kind=${this.hasActiveFilters ? 'no-results' : 'empty'}
          heading=${this.emptyResultText}
        ></table-state
      ></sl-card>`;
    }
    return html`
      <sl-card class="table-card">
        <data-table
          .table=${this.table}
          .rows=${this.visibleRows}
          .selection=${this.selection}
          .rowActions=${(row: FlowListRow) => this.getRowActions(row)}
          .rowLabel=${(row: FlowListRow) => row.name}
          .rowClass=${() => 'flow-row'}
          .stickyHeader=${false}
          windowed
          table-class="flows-table"
          label="Flows"
          noun="flows"
          activatable
          @row-activate=${(event: CustomEvent) =>
            this.handleRowClick(event.detail.event, event.detail.row)}
        ></data-table>
      </sl-card>
    `;
  }

  /** The list's columns. Ids are stored and linked: renaming one is a break. */
  private flowColumns(): Array<ListColumn<FlowListRow>> {
    const rangeNote = () => `In the last ${this.rangeLabel}${this.sampleNote}`;
    return [
      {
        id: 'flow',
        header: 'Flow',
        hideable: false,
        firstSort: 'asc',
        value: (row) => row.name,
        searchText: (row) => `${row.name} ${row.presetLabel}`,
        cellClass: 'flow-cell',
        cellTitle: (row) => row.name,
        cell: (row) =>
          html`<div class="flow-identity">
            <sl-icon name=${row.icon}></sl-icon>
            <div class="flow-identity-text">
              <a class="row-link" href=${row.detailUrl}>${row.name}</a>
              <div class="row-subtitle" title=${row.presetLabel}>
                ${row.presetLabel}
              </div>
              ${modelHealthMarker(row.source)}
            </div>
          </div>`,
      },
      {
        id: 'trigger',
        header: 'Trigger',
        firstSort: 'asc',
        value: (row) => row.triggerLabel,
        cellClass: 'muted-cell',
        cellTitle: (row) => row.triggerTitle,
        cell: (row) => row.triggerLabel,
      },
      {
        id: 'status',
        header: 'Status',
        firstSort: 'asc',
        value: (row) => row.statusLabel,
        cell: (row) =>
          html`<sl-badge
            class="status-chip"
            variant=${FLOW_STATUS_VARIANTS[row.status]}
            pill
            >${row.statusLabel}</sl-badge
          >`,
      },
      {
        id: 'last_run',
        header: 'Last run',
        headerClass: 'col-last-run',
        sort: 'number',
        value: (row) => {
          const time = timeValue(row.lastRun?.start_time || row.lastRunAt);
          return Number.isFinite(time) ? time : 0;
        },
        searchText: () => '',
        cell: (row) => this.renderLastRun(row),
      },
      {
        id: 'runs',
        header: 'Runs',
        numeric: true,
        sort: 'number',
        value: (row) => row.runs,
        searchText: () => '',
        cellTitle: rangeNote,
        cell: (row) =>
          row.runs === null
            ? '—'
            : row.runs > 0
              ? html`<a
                  class="row-link"
                  style="display: inline;"
                  href=${consoleHref(`/console/flows/executions?flow_id=${row.id}`)}
                  >${row.runs.toLocaleString()}</a
                >`
              : html`<span class="muted-cell">0</span>`,
      },
      {
        id: 'failed',
        header: 'Failed',
        numeric: true,
        sort: 'number',
        value: (row) => row.failed,
        searchText: () => '',
        cellTitle: rangeNote,
        cell: (row) =>
          row.failed === null
            ? '—'
            : row.failed > 0
              ? row.failed.toLocaleString()
              : html`<span class="muted-cell">0</span>`,
      },
      {
        // Tokens before cost, over the same window, and silent for the
        // same reason the cost is.
        id: 'tokens',
        available: () => this.canViewCost,
        header: 'Tokens',
        numeric: true,
        sort: 'number',
        value: (row) => totalTokensOf(row.tokenUsage),
        searchText: () => '',
        cellTitle: () => `Tokens, last ${this.rangeLabel}`,
        cell: (row) =>
          row.tokenUsage?.total_tokens === 0 &&
          totalTokensOf(row.tokenUsage) === 0
            ? '0'
            : html`<token-figures
                total-only
                .usage=${row.tokenUsage}
              ></token-figures>`,
      },
      {
        // Only a server that measured this window can state a spend for it.
        // Without stats_since the cost is unknown, and "-" says that;
        // "$0.00" would be a figure the page made up.
        id: 'cost',
        available: () => this.canViewCost,
        header: '$ est.',
        pickerLabel: 'Estimated cost',
        numeric: true,
        sort: 'number',
        value: (row) => row.cost ?? undefined,
        sortUndefined: 'last',
        searchText: () => '',
        cellTitle: () => `Estimated spend, last ${this.rangeLabel}`,
        cell: (row) =>
          this.canViewCost && (row.cost !== null || row.unpricedRequests)
            ? flowPrice(row.cost, row.unpricedRequests, true)
            : html`<span class="muted-cell">-</span>`,
      },
    ];
  }

  private renderLastRun(row: FlowListRow) {
    if (row.runs === null) return 'Last run unavailable';
    const run = row.lastRun;
    if (!run) {
      // The server knows when the flow last ran even when that run is outside
      // the executions this page holds. Saying "No run" over a run the same
      // row counts is the contradiction this cell used to print.
      if (row.lastRunAt) {
        return html`<span
          class="muted-cell"
          title=${formatLocalDateTime(row.lastRunAt)}
          >Ran ${formatRelativeTime(row.lastRunAt)}</span
        >`;
      }
      return html`<span class="muted-cell"
        >No run in the last ${this.rangeLabel}</span
      >`;
    }
    const duration = executionDurationText(run);
    // Two lines, like the Flow cell: the outcome and what the run was about
    // on top, when and how long underneath. On one line the subject was the
    // only thing that could give way, and it did, down to "s.".
    return html`
      <a
        class="last-run"
        href=${consoleHref(`/console/flows/executions/${run.id}`)}
        style="text-decoration: none; color: inherit;"
      >
        <span class="last-run-line">
          ${this.renderRunStatusChip(run.status)} ${renderExecutionSubject(run)}
        </span>
        <span class="meta" title=${formatLocalDateTime(run.start_time)}
          >${formatRelativeTime(run.start_time)}${duration ? ` · ${duration}` : ''}</span
        >
      </a>
    `;
  }

  /**
   * Only the row or card background needs explicit navigation. Links must
   * bubble to the document router, including the anchor inside an Edit button.
   */
  private handleRowClick(
    event: MouseEvent | KeyboardEvent,
    row: FlowListRow
  ): void {
    if (event.defaultPrevented) return;
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      (event instanceof MouseEvent && event.button !== 0)
    ) {
      return;
    }
    for (const node of event.composedPath()) {
      if (!(node instanceof HTMLElement)) continue;
      if (node === event.currentTarget) break;
      const tag = node.tagName.toLowerCase();
      if (
        tag === 'a' ||
        tag === 'button' ||
        tag === 'sl-button' ||
        tag === 'sl-menu-item' ||
        tag === 'resource-actions'
      ) {
        return;
      }
    }
    this.paged?.rememberRow(row.id, event);
    Router.go(row.detailUrl);
  }

  private get emptyResultText(): string {
    return this.hasActiveFilters
      ? this.hasPartialFlowSnapshot
        ? 'No saved flows match these filters.'
        : 'No flows match these filters.'
      : 'No flows yet.';
  }

  /** Draws only the cards near the screen; the table does its own rows. */
  private readonly cardWindow = new WindowedRows(this, {
    container: () => this.renderRoot.querySelector('.flows-grid'),
    overscan: 3,
    estimate: 260,
    grid: true,
    spacer: (height) =>
      html`<div
        aria-hidden="true"
        style="grid-column: 1 / -1; overflow-anchor: none; height: ${height}px"
      ></div>`,
  });

  private renderCardsView() {
    const rows = this.visibleRows;
    if (rows.length === 0) {
      return html`<div class="empty-state">${this.emptyResultText}</div>`;
    }
    return html`
      <div class="flows-grid">
        ${this.cardWindow.render(
          rows,
          (row) => row.id,
          (line, key) =>
            repeat(
              line,
              (row) => row.id,
              (row) =>
                this.renderFlowCard(row, row.id === key ? key : undefined)
            )
        )}
      </div>
    `;
  }

  /** `windowKey` marks the first card of a drawn row of cards. */
  renderFlowCard(row: FlowListRow, windowKey?: string) {
    const running = Number(row.source.execution_stats?.running_execs || 0);
    // The overflow menu assigns href to window.location. Its items are
    // commands, so route Open and Edit like the paged list's menu.
    const menuActions = this.getRowActions(row).map((action) => {
      const { href } = action;
      return href
        ? { ...action, href: undefined, onClick: () => Router.go(href) }
        : action;
    });
    // A card carries no aria-selected: there is no container role for a grid
    // of cards that would make it honest. The checkbox states the selection.
    return html`
      <sl-card
        class="flow-card"
        data-selection-id=${row.id}
        data-window=${windowKey ?? nothing}
        @click=${(event: MouseEvent) => {
          if (event.altKey || window.getSelection()?.toString()) return;
          this.handleRowClick(event, row);
        }}
      >
        <div slot="header" class="flow-header">
          <div class="flow-title">
            <span @click=${(event: Event) => event.stopPropagation()}>
              ${this.renderSelectCheckbox(row)}
            </span>
            <sl-icon name=${row.icon}></sl-icon>
            <a href=${row.detailUrl}>${row.name}</a>
          </div>
          <div
            class="card-actions"
            @click=${(event: Event) => event.stopPropagation()}
            @keydown=${(event: Event) => event.stopPropagation()}
          >
            <resource-actions
              .actions=${menuActions}
              menu-only
            ></resource-actions>
          </div>
        </div>

        ${this.renderFlowDescription(row.name, row.description)}

        <div class="card-meta">
          <span class="stat-item">
            <sl-badge
              class="status-chip"
              variant=${FLOW_STATUS_VARIANTS[row.status]}
              pill
              >${row.statusLabel}</sl-badge
            >
          </span>
          <span class="stat-item" title=${row.triggerTitle}>
            <sl-icon name="lightning"></sl-icon>${row.triggerLabel}
          </span>
          ${this.renderScheduleStat(row.source)}
          ${modelHealthMarker(row.source)}
          ${
            row.runs === null
              ? nothing
              : html`<span
                  class="stat-item"
                  title=${`In the last ${this.rangeLabel}${this.sampleNote}`}
                >
                  <sl-icon name="play-circle"></sl-icon>${row.runs}
                  runs${row.failed ? `, ${row.failed} failed` : ''}
                </span>`
          }
          ${
            this.canViewCost && (row.cost !== null || row.unpricedRequests)
              ? html`<span class="stat-item"
                  >${flowPrice(row.cost, row.unpricedRequests)}</span
                >`
              : nothing
          }
          ${
            running > 0
              ? html`<span class="stat-item"
                  ><sl-badge class="status-chip" variant="neutral" pill
                    >${running} running</sl-badge
                  ></span
                >`
              : nothing
          }
        </div>

        <div slot="footer" class="flow-footer">
          ${this.renderCardLastRun(row)}
          <div class="flow-footer-actions">
            <sl-button size="small" href=${`${row.detailUrl}?edit=true`}>
              <sl-icon slot="prefix" name="pencil"></sl-icon>
              Edit
            </sl-button>
            <!-- Outline, not filled: a grid of cards with a filled button
                 each has as many primaries as it has flows, and the page's
                 one primary is Create flow (DESIGN.md, "Buttons"). -->
            <sl-button
              size="small"
              outline
              ?disabled=${row.status === 'paused' || !manualStartAllowed(row.source)}
              ?loading=${this.triggeringFlowId === row.id}
              @click=${(e: Event) => {
                e.stopPropagation();
                if (!e.defaultPrevented) void this.triggerRun(row);
              }}
            >
              <sl-icon slot="prefix" name="play-fill"></sl-icon>
              Run now
            </sl-button>
          </div>
        </div>
      </sl-card>
    `;
  }

  /**
   * The card's footer answers "did it work last time": the outcome, what the
   * run was about and when, on one line, the same three facts the table's
   * Last run column prints. Without it a card is a name and two buttons.
   */
  private renderCardLastRun(row: FlowListRow) {
    if (row.runs === null)
      return html`<span class="card-last-run muted-cell"
        >Last run unavailable</span
      >`;
    const run = row.lastRun;
    if (!run) {
      return html`<span class="card-last-run muted-cell"
        >${
          row.lastRunAt
            ? html`Ran ${formatRelativeTime(row.lastRunAt)}`
            : 'No run yet'
        }</span
      >`;
    }
    return html`
      <a
        class="card-last-run"
        href=${consoleHref(`/console/flows/executions/${run.id}`)}
        title=${formatLocalDateTime(run.start_time)}
      >
        ${this.renderRunStatusChip(run.status)} ${renderExecutionSubject(run)}
        <span class="meta">${formatRelativeTime(run.start_time)}</span>
      </a>
    `;
  }

  /**
   * When the next run happens, on the card only.
   *
   * The table says it in the Trigger cell's title, where a column cannot spare
   * a second line; a card has the room, and "when does this fire next" is the
   * question a scheduled flow raises. Neutral meta, not a warning badge: a
   * suspended schedule is a state the operator chose, and red is reserved for
   * failures (DESIGN.md, "Colour").
   */
  renderScheduleStat(flow: FlowListItem) {
    const schedule = flow.schedule_state;
    if (flow.trigger_event_source !== 'schedule' || !schedule) {
      return nothing;
    }
    return html`
      <span class="stat-item" title=${schedule.description || 'Schedule'}>
        <sl-icon name="clock"></sl-icon>
        <span
          >${
            !schedule.active
              ? 'Schedule paused'
              : schedule.next_run_at
                ? `Next run ${formatLocalDateTime(schedule.next_run_at)}`
                : 'No upcoming runs'
          }</span
        >
      </span>
    `;
  }

  /**
   * The flows fetch failed. "No flows yet" would be a lie with a Create flow
   * button under it, so the page says what happened and offers the retry.
   */
  private renderLoadError() {
    return html`
      <div class="empty-state empty-state-wrapper">
        <sl-card class="empty-card">
          <div class="empty-card-body">
            <div class="empty-icon-circle">
              <sl-icon name="exclamation-triangle"></sl-icon>
            </div>
            <h3 class="empty-card-title">Could not load your flows</h3>
            <p class="empty-card-desc">
              ${this.loadError} Try again in a moment.
            </p>
            <sl-button
              class="empty-cta-btn"
              variant="primary"
              @click=${() => void this.loadData()}
            >
              <sl-icon slot="prefix" name="arrow-clockwise"></sl-icon>
              Try again
            </sl-button>
          </div>
        </sl-card>
      </div>
    `;
  }

  private renderEmptyAccount() {
    return html`
      <div class="empty-state empty-state-wrapper">
        <sl-card class="empty-card">
          <div class="empty-card-body">
            <div class="empty-icon-circle">
              <sl-icon name="diagram-3"></sl-icon>
            </div>
            <h3 class="empty-card-title">No flows yet</h3>
            <p class="empty-card-desc">
              Flows start an agent when something happens: a new issue, a
              webhook or a schedule. Create one from scratch or start from a
              preset below.
            </p>
            <sl-button
              class="empty-cta-btn"
              variant="primary"
              @click=${() => Router.go('/console/flows/new')}
            >
              <sl-icon slot="prefix" name="plus-lg"></sl-icon>
              Create flow
            </sl-button>
          </div>
        </sl-card>
      </div>
    `;
  }

  renderPresetCard(preset: FlowListItem) {
    return html`
      <sl-card class="flow-card">
        <div slot="header" class="flow-header">
          <div class="flow-title">
            <sl-icon name=${preset.icon || 'gear'}></sl-icon>
            ${preset.name}
          </div>
          <div class="flow-footer-actions">
            ${
              !this.paged || this.paged.can('create_flows')
                ? html`<sl-button
                    size="small"
                    @click=${() => this.clonePreset(preset.id)}
                  >
                    Use preset
                  </sl-button>`
                : nothing
            }
            ${
              preset.account_id && this.permitted('delete')
                ? html`
                    <sl-button
                      size="small"
                      variant="danger"
                      outline
                      @click=${() => this.removePreset(preset.id, preset.name)}
                    >
                      Remove
                    </sl-button>
                  `
                : nothing
            }
          </div>
        </div>
        ${this.renderFlowDescription(preset.name, preset.description || '')}
      </sl-card>
    `;
  }

  private historyVisible(exec: FlowExecution): boolean {
    const flow = this.flows.find((row) => row.id === exec.flow_id);
    return (
      !flow || (flow.execution_stats !== null && !this.paged?.shared(flow))
    );
  }

  renderExecutionItem(exec: FlowExecution) {
    const flow = this.flows.find((f) => f.id === exec.flow_id);
    const duration = executionDurationText(exec);
    const href = consoleHref(`/console/flows/executions/${exec.id}`);
    const name = flow?.name || exec.flow_name || 'Unknown flow';
    // The row stays clickable as a convenience; the name is a real link
    // (keyboard, cmd-click) and the arrow a labelled link to the same run.
    return html`
      <div
        class="execution-item"
        @click=${(event: MouseEvent) => this.handleExecutionItemClick(event, href)}
      >
        <div class="execution-info">
          ${this.renderRunStatusChip(exec.status)}
          <div style="min-width: 0;">
            <a class="row-link" href=${href}>${name}</a>
            <div class="row-subtitle">
              Started
              <span title=${formatLocalDateTime(exec.start_time)}
                >${formatRelativeTime(exec.start_time)}</span
              >${duration ? ` · ${duration}` : ''}
            </div>
          </div>
        </div>
        <div
          class="execution-item-actions"
          @click=${(event: Event) => event.stopPropagation()}
        >
          <resource-actions
            .actions=${this.executionActions(exec)}
          ></resource-actions>
          <sl-icon-button
            name="arrow-right"
            label=${`Open run of ${name}`}
            href=${href}
          ></sl-icon-button>
        </div>
      </div>
    `;
  }

  /**
   * A click on the in-flight row opens the run, unless it was meant for a
   * link (which navigates itself) or used a modifier to open a new tab.
   */
  private handleExecutionItemClick(event: MouseEvent, href: string) {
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
      if (node.classList.contains('execution-item')) break;
      if (node.tagName.toLowerCase() === 'a') return;
    }
    Router.go(href);
  }

  /**
   * A run's status chip, in the taxonomy the executions pages use: neutral in
   * flight, amber waiting on a person, green succeeded, solid red broken.
   */
  private renderRunStatusChip(status: string) {
    const variant = executionStatusVariant(status);
    return html`<sl-badge
      class="status-chip ${variant === 'danger' ? 'solid' : ''}"
      pill
      variant=${variant}
      >${executionStatusLabel(status)}</sl-badge
    >`;
  }

  /**
   * What a run in flight offers here, from the one registry the executions
   * list and the execution page read. Stop is the point: a queued run could
   * be seen from this page but only stopped from another one.
   */
  private executionActions(exec: FlowExecution): ResourceAction[] {
    if (
      !this.historyVisible(exec) ||
      (this.paged && !this.paged.can('execute_flows'))
    )
      return [];
    return actionsFor('flow-execution', exec, {
      onCancel: () => void this.stopExecution(exec),
    });
  }

  /**
   * Stop a run from the Flows page, with the confirmation the executions
   * list asks for, and show the result at once.
   *
   * The row is dropped from the in-flight list as soon as the command is
   * accepted rather than waiting for a websocket update: a run stopped
   * before it was ever dispatched has no runtime to publish one.
   */
  private async stopExecution(exec: FlowExecution): Promise<void> {
    if (!this.historyVisible(exec)) return;
    const connection = this.connection;
    const confirmed = await confirmStopExecution(exec);
    if (
      !confirmed ||
      connection !== this.connection ||
      !this.historyVisible(exec) ||
      (this.paged && !this.paged.can('execute_flows'))
    )
      return;

    try {
      await sendCommandToExecution(exec.id, 'stop');
      if (connection !== this.connection) return;
      this.activeExecutions = this.activeExecutions.filter(
        (row) => row.id !== exec.id
      );
      this.executions = this.executions.map((row) =>
        row.id === exec.id ? { ...row, status: 'STOPPED' } : row
      );
      await this.refreshExecutions();
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? error.message
          : 'Could not stop the run. Try again.',
        'danger'
      );
    }
  }

  /** Under a cent renders four decimals rather than collapsing to $0.00. */

  async clonePreset(presetId: string) {
    if (this.paged && !this.paged.can('create_flows')) return;
    Router.go(`/console/flows/new?preset_id=${encodeURIComponent(presetId)}`);
  }

  /**
   * Remove an account preset, after asking: one misclick used to delete a
   * preset the team saved, and a failure was an unhandled rejection.
   */
  async removePreset(presetId: string, presetName = 'this preset') {
    if (!this.permitted('delete')) return;
    const connection = this.connection;
    const confirmed = await confirmDialog({
      title: 'Remove preset',
      message: `Remove "${presetName}"?`,
      detail: 'Flows created from it keep working. This cannot be undone.',
      confirmLabel: 'Remove preset',
      variant: 'danger',
    });
    if (
      !confirmed ||
      connection !== this.connection ||
      !this.permitted('delete')
    )
      return;
    try {
      await deleteFlow(presetId);
      if (connection !== this.connection) return;
      const groups = this.renderRoot.querySelector('console-flow-groups');
      if (groups) groups.presetRemoved();
      else {
        this.invalidateGrouped();
        this.paged?.invalidate();
      }
    } catch (error) {
      showToast(
        error instanceof Error && error.message
          ? `Could not remove the preset: ${error.message}`
          : 'Could not remove the preset. Try again.',
        'danger'
      );
      return;
    }
    showToast(`Removed "${presetName}".`, 'success');
    this.presetsLoaded = false;
    await this.ensurePresetsLoaded();
  }

  private togglePresets() {
    this.showPresets = !this.showPresets;
    if (this.showPresets) {
      void this.ensurePresetsLoaded();
    }
  }

  private truncateDescription(description: string): string {
    const maxLength = 140;
    if (description.length <= maxLength) {
      return description;
    }

    const truncated = description.slice(0, maxLength).trimEnd();
    const lastSpace = truncated.lastIndexOf(' ');
    const preview =
      lastSpace > 80 ? truncated.slice(0, lastSpace).trimEnd() : truncated;
    return `${preview}...`;
  }

  private renderFlowDescription(title: string, description: string) {
    const text = description?.trim();
    const shouldShowFull = (text?.length ?? 0) > 140;
    const preview = text ? this.truncateDescription(text) : '';

    return html`
      <div class="flow-description">
        ${
          text
            ? html`
                <div class="flow-description-text">${preview}</div>
                ${
                  shouldShowFull
                    ? html`
                        <sl-button
                          class="flow-description-action"
                          size="small"
                          variant="text"
                          @click=${(event: Event) => {
                            event.stopPropagation();
                            this.expandedDescription = {
                              title,
                              description: text,
                            };
                          }}
                        >
                          Show full description
                        </sl-button>
                      `
                    : nothing
                }
              `
            : html`<span class="flow-description-placeholder"
                >No description</span
              >`
        }
      </div>
    `;
  }

  private sortPresets(presets: FlowListItem[]): FlowListItem[] {
    return [...presets].sort((a, b) => {
      const aIsPR = a.name?.toLowerCase().includes('pull request reviewer')
        ? 0
        : 1;
      const bIsPR = b.name?.toLowerCase().includes('pull request reviewer')
        ? 0
        : 1;
      return aIsPR - bIsPR;
    });
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'flows-view': FlowsView;
  }
}
