import { feeDetails, feeComparison, feeStyles } from './subscription-fees';
import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
import { disclose } from '../../console-motion';
import '../../components/pull-request-spend';
import { pinControl } from '../../components/pin-view';
/**
 * The Spend body of the new console: one notice strip, the cumulative spend
 * chart against a matching limit, and spend grouped by person, agent, flow or
 * model with the work behind each group.
 *
 * Every region reads on its own (series, notice, groups, count) against the
 * same window, paints a cached answer at once and refreshes it, and fails
 * and retries alone. Today's breakdowns stay below it in the host view.
 */
import { LitElement, css, html, nothing, svg, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/button-group/button-group.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../../styles/console-dialog';
import {
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
} from '../../console-inbox-item';
import { repriceFacts, repriceStyles } from '../../components/reprice-usage';
import { validFilterDate } from '../../utils/list-filter-url';
import {
  currentConsoleSession,
  type ConsoleSession,
} from '../../console-session';
import { hasPermission } from '../../permissions';
import { Router } from '../../router';
import { consoleHref } from '../../console-route-aliases';
import { replaceListFilters } from '../../utils/list-filter-url';
import {
  ceilToMinute,
  normalizeTimeRangeKey,
  resolveTimeRange,
  type TimeRangeKey,
} from '../../utils/time-range';
import {
  investigationClock,
  investigationHref,
  type RequestScope,
  requestScope,
} from './cost-investigation';
import {
  type GroupQuery,
  type GroupState,
  type RepricePreview,
  type SpendAttention,
  type SpendDates,
  type SpendDimension,
  type SpendGroup,
  type SpendGroups,
  type SpendPriceGap,
  type SpendRange,
  type SpendSelection,
  type SpendSeries,
  type SpendWork,
  SpendReadError,
  primeSpend,
  readSpend,
  bindSpendScope,
  countSpendGroups,
  type SpendGroupCount,
  formatShare,
  formatTrend,
  formatUsd,
  getCoveredUse,
  getSpendAttention,
  getSpendGroups,
  getSpendSeries,
  getSpendWork,
  repricePastUsage,
} from '../../spend-api';

import { formatCount } from '../../utils/count-format';
import { listPriceText, type CoveredUse } from '../../utils/cost-label';

export const PAGE_SIZE = 50;
const DIMENSIONS: readonly {
  value: SpendDimension | 'pull_request';
  label: string;
  plural: string;
}[] = [
  { value: 'person', label: 'Person', plural: 'people' },
  { value: 'agent', label: 'Agent', plural: 'agents' },
  { value: 'flow', label: 'Flow', plural: 'flows' },
  { value: 'model', label: 'Model', plural: 'models' },
  { value: 'pull_request', label: 'Pull request', plural: 'pull requests' },
];
const RANGES: readonly { value: SpendRange; label: string }[] = [
  { value: 'period', label: 'Budget period' },
  { value: '24h', label: '24h' },
  { value: '7d', label: '7d' },
  { value: '30d', label: '30d' },
  { value: '1y', label: '1y' },
];
/** Longest a single reprice request may cover, matching the server. */
export const REPRICE_MAX_DAYS = 92;

type Region<T> =
  | { status: 'loading'; value?: T }
  | { status: 'ready'; value: T }
  | { status: 'error'; value?: T };

/** The same windows as other pages name them, so their links keep the range. */
const RANGE_NAMES: Partial<Record<TimeRangeKey, SpendRange>> = {
  'last-24h': '24h',
  'last-7': '7d',
  'last-30': '30d',
  'last-365': '1y',
};
const MAX_DAYS = 366;
const DATE_KEYS = ['start_date', 'end_date', 'start', 'end'] as const;
const SCOPE_DIMENSIONS = ['flow', 'agent', 'model'] as const;

export interface Selection {
  range?: SpendRange;
  month?: string;
  /** Exact dates from a link; they win over `range` and `month`. */
  dates?: SpendDates;
  /** One flow, agent or model named by a link. */
  only?: { dimension: SpendDimension; key: string };
  /** What the link asked for that this page could not do. */
  notice?: string;
  dimension: SpendDimension | 'pull_request';
  search: string;
  sort: 'amount' | 'name';
  offset: number;
}

/** A date or a timestamp as an exact UTC instant; a bare date is midnight. */
function instant(value: string | null): string | null {
  if (!value) return null;
  if (validFilterDate(value)) return value + 'T00:00:00Z';
  const zoned = /(Z|[+-]\d{2}:\d{2})$/.test(value) ? value : value + 'Z';
  return /^\d{4}-\d{2}-\d{2}T/.test(value) && !Number.isNaN(Date.parse(zoned))
    ? zoned
    : null;
}

function readDates(
  params: URLSearchParams
): Pick<Selection, 'dates' | 'notice' | 'range'> {
  if (DATE_KEYS.some((key) => params.get(key))) {
    const start = instant(params.get('start_date') ?? params.get('start'));
    const end = instant(params.get('end_date') ?? params.get('end'));
    const length = start && end ? Date.parse(end) - Date.parse(start) : 0;
    if (start && end && length > 0 && length <= MAX_DAYS * 86_400_000)
      return { dates: { start, end } };
    return {
      notice:
        length > 0
          ? 'This link covers more than a year, so its dates were not used.'
          : 'The dates in this link are not valid, so they were not used.',
    };
  }
  const value = params.get('range');
  if (RANGES.some((r) => r.value === value))
    return { range: value as SpendRange };
  const key = normalizeTimeRangeKey(value);
  if (!key) return {};
  if (key === 'all')
    return { range: '1y', notice: 'Spend shows at most one year.' };
  if (RANGE_NAMES[key]) return { range: RANGE_NAMES[key] };
  const window = resolveTimeRange(key, ceilToMinute());
  return { dates: { start: window.startDate!, end: window.endDate! } };
}

function readOnly(
  scope: RequestScope,
  group: string | null
): Selection['only'] {
  for (const dimension of SCOPE_DIMENSIONS) {
    const key = scope[dimension];
    if (key && (!group || group === dimension)) return { dimension, key };
  }
  return undefined;
}

/** Read the page selection from the URL, keeping unknown params untouched. */
export function readSelection(search: string): Selection {
  const params = new URLSearchParams(search);
  const month = params.get('month');
  const group = params.get('group');
  const page = Number(params.get('page') ?? '1');
  const only = readOnly(requestScope(search), group);
  return {
    ...readDates(params),
    ...(month && /^\d{4}-\d{2}$/.test(month) ? { month } : {}),
    ...(only ? { only } : {}),
    dimension:
      only?.dimension ??
      (DIMENSIONS.some((d) => d.value === group)
        ? (group as SpendDimension | 'pull_request')
        : 'person'),
    search: params.get('q') ?? '',
    sort: params.get('sort') === 'name' ? 'name' : 'amount',
    offset: Number.isSafeInteger(page) && page > 1 ? (page - 1) * PAGE_SIZE : 0,
  };
}

/** `2 Mar to 8 Mar 2026`; the end is exclusive, so midnight names the day before. */
export function datesLabel(dates: SpendDates): string {
  const last = new Date(Date.parse(dates.end) - 1);
  const format = (date: Date): string =>
    date.toLocaleDateString('en-GB', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
      timeZone: 'UTC',
    });
  const names = [format(new Date(dates.start)), format(last)];
  return names[0] === names[1] ? names[0] : names.join(' to ');
}

/**
 * `1–50 of 348 people`, or `36 agents · 1–38 of 38 rows`. The count arrives on
 * its own and may lag; until then nothing says how many rows are agents.
 */
export function rangeLabel(
  offset: number,
  shown: number,
  count: SpendGroupCount | number | null,
  plural: string,
  one = plural
): string {
  const total = typeof count === 'number' ? count : (count?.count ?? null);
  const named = typeof count === 'number' ? count : (count?.named ?? null);
  if (!shown)
    return total === null ? '' : `0 of ${total.toLocaleString()} ${plural}`;
  const span = `${offset + 1}–${offset + shown}`;
  if (total === null) return `Rows ${span}`;
  // "No agent" and "Flow runs" are rows, not agents.
  return named === total
    ? `${span} of ${total.toLocaleString()} ${plural}`
    : `${named!.toLocaleString()} ${named === 1 ? one : plural} · ${span} of ${total.toLocaleString()} rows`;
}

/** Variant of the state chip. Unpriced and partial are never shown as free. */
export function stateVariant(state: GroupState): string {
  if (state === 'Unpriced') return 'warning';
  if (state === 'Partial') return 'warning';
  if (state === 'Actual') return 'success';
  return 'neutral';
}

/** Render only the status colours supported by the console. */
export function usageChip(label: string, variant: string) {
  switch (variant) {
    case 'success':
      return html`<sl-badge class="chip" pill variant="success"
        >${label}</sl-badge
      >`;
    case 'danger':
      return html`<sl-badge class="chip" pill variant="danger"
        >${label}</sl-badge
      >`;
    case 'warning':
      return html`<sl-badge class="chip" pill variant="warning"
        >${label}</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" pill variant="neutral"
        >${label}</sl-badge
      >`;
  }
}

/** Add a safe return link to a Fix price target. */
export function fixPriceHref(gap: SpendPriceGap, back: string): string {
  const url = new URL(gap.fix_href, location.origin);
  url.searchParams.set('back', back);
  return consoleHref(url.pathname + url.search);
}

function shortDate(iso: string): string {
  const date = new Date(iso + 'T00:00:00Z');
  return date.toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    timeZone: 'UTC',
  });
}

/** A round axis step so `steps` of it cover `value`: 1, 2, 2.5 or 5 × 10^k. */
export function niceStep(value: number, steps: number): number {
  const raw = value / steps;
  if (!(raw > 0)) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (step * magnitude >= raw) return step * magnitude;
  }
  return 10 * magnitude;
}

/** Split a series into runs of present values, so gaps break the line. */
export function lineRuns(
  values: readonly (number | null)[]
): { start: number; values: number[] }[] {
  const runs: { start: number; values: number[] }[] = [];
  let current: { start: number; values: number[] } | null = null;
  values.forEach((value, index) => {
    if (value === null) {
      current = null;
      return;
    }
    if (!current) {
      current = { start: index, values: [] };
      runs.push(current);
    }
    current.values.push(value);
  });
  return runs;
}

function periodOf({ range, month, dates }: Selection): SpendSelection {
  return dates ? { dates } : { range, month };
}

function periodFilters(period: SpendSelection): Record<string, string> {
  return {
    range: period.range ?? '',
    month: period.month ?? '',
    ...(period.dates ?? {}),
  };
}

function groupQueryOf(selection: Selection): GroupQuery {
  const { only } = selection;
  return {
    ...periodOf(selection),
    dimension: selection.dimension as SpendDimension,
    search: only?.key ?? (selection.search || undefined),
    sort: selection.sort,
    // The search also matches longer names, so read enough to find the one.
    limit: only ? 200 : PAGE_SIZE,
    offset: only ? 0 : selection.offset,
  };
}

function groupFilters(selection: Selection): Record<string, string | number> {
  const query = groupQueryOf(selection);
  return {
    ...periodFilters(periodOf(selection)),
    dimension: query.dimension,
    search: query.search ?? '',
    sort: query.sort ?? 'amount',
    offset: query.offset ?? 0,
    ...(selection.only ? { only: 1 } : {}),
  };
}

/** Read the chart and then the first groups of Spend ahead of a visit. */
export async function warmSpend({
  cache,
  permissions,
}: ConsoleSession): Promise<void> {
  if (!hasPermission(permissions, 'view_cost')) return;
  const selection = readSelection('');
  const period = periodOf(selection);
  await primeSpend(cache, 'spend.series', periodFilters(period), (signal) =>
    getSpendSeries(period, signal)
  );
  await primeSpend(cache, 'spend.groups', groupFilters(selection), (signal) =>
    getSpendGroups(groupQueryOf(selection), signal)
  );
}

/** Which amounts the chart shows, remembered on this device. */
const CHART_KEY = 'preloop.spend.chart';
/** `width:height` the chart card last had here, so it can keep its place. */
const CHART_ROOM_KEY = 'preloop.spend.chart-room';

/** The height the card had at this width, or null when it was never drawn. */
function chartRoom(width: number): number | null {
  const [w, height] = (localStorage.getItem(CHART_ROOM_KEY) ?? '')
    .split(':')
    .map(Number);
  return w === width && height > 0 && height < 2000 ? height : null;
}

@customElement('spend-console')
export class SpendConsole extends LitElement {
  static styles = [
    feeStyles,
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    repriceStyles,
    css`
      :host {
        display: block;
      }
      .strip {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        margin-bottom: var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-large);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          transparent
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        font-size: var(--console-text-body);
      }
      .strip p {
        margin: 0;
        flex: 1;
        min-width: 0;
      }
      .card {
        background: var(--console-surface, var(--sl-panel-background-color));
        border: 1px solid var(--console-card-border, transparent);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-large);
      }
      .chart-head {
        display: flex;
        align-items: flex-start;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
      }
      .chart-head h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .headline {
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        gap: var(--sl-spacing-small) var(--sl-spacing-medium);
        margin: var(--sl-spacing-x-small) 0 var(--sl-spacing-medium);
        min-height: 2rem;
      }
      .total {
        font-size: var(--console-stat-value);
        font-weight: 600;
        font-variant-numeric: tabular-nums;
      }
      /* The figures arrive above the chart: hold their room, not an empty end. */
      .chart-card.pending {
        box-sizing: border-box;
        display: flex;
        flex-direction: column;
        min-height: 32.375rem;
      }
      .chart-card.pending .headline {
        flex: 1;
      }
      .headline .covered {
        flex-basis: 100%;
      }
      .headline .covered strong {
        color: var(--sl-color-neutral-900);
        font-weight: 600;
      }
      .total small {
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      select,
      input[type='search'],
      input[type='date'] {
        min-height: 2.25rem;
        padding: 0 var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--sl-input-border-color);
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        font: inherit;
        font-size: var(--console-text-body);
      }
      .graph {
        position: relative;
        height: 11rem;
      }
      .graph svg {
        width: 100%;
        height: 100%;
        overflow: visible;
      }
      .graph:focus-visible {
        outline: 2px solid var(--sl-color-primary-500);
        outline-offset: 4px;
        border-radius: var(--sl-border-radius-medium);
      }
      .chart-tools {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
      }
      .bar {
        fill: var(--sl-color-primary-500);
      }
      .bar.active {
        fill: var(--sl-color-primary-700);
      }
      .axis {
        fill: var(--console-meta-color);
        font-size: 12px;
      }
      .grid {
        stroke: var(--sl-color-neutral-200);
        stroke-width: 1;
      }
      .line {
        fill: none;
        stroke: var(--sl-color-neutral-900);
        stroke-width: 2;
        vector-effect: non-scaling-stroke;
      }
      .limit {
        stroke: var(--sl-color-neutral-500);
        stroke-dasharray: 4 4;
        stroke-width: 1;
        vector-effect: non-scaling-stroke;
      }
      .tip {
        position: absolute;
        top: 0;
        transform: translateX(-50%);
        padding: 2px 8px;
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-tooltip-background-color, #18181b);
        color: var(--sl-tooltip-color, #fff);
        font-size: var(--console-text-meta);
        white-space: nowrap;
        pointer-events: none;
      }
      details.amounts summary {
        cursor: pointer;
        color: var(--sl-color-primary-600);
        font-size: var(--console-text-meta);
        margin-top: var(--sl-spacing-small);
      }
      .tools {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        padding: var(--sl-spacing-large) 0 var(--sl-spacing-medium);
      }
      @media (max-width: 767px) {
        .group-word {
          position: absolute;
          clip-path: inset(50%);
        }
      }
      .tools label {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .tools input[type='search'] {
        width: 14rem;
      }
      .sort-toggle {
        display: none;
        min-height: var(--hit, 2.75rem);
        padding: 0 var(--sl-spacing-medium);
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--sl-input-border-color);
        background: transparent;
        color: inherit;
        font: inherit;
        font-size: var(--console-text-body);
        cursor: pointer;
      }
      .pager {
        margin-left: auto;
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        color: var(--console-meta-color);
        font-size: var(--console-text-body);
      }
      .pager span {
        margin-right: var(--sl-spacing-small);
      }
      .icon-button {
        display: inline-grid;
        place-items: center;
        width: 2.25rem;
        height: 2.25rem;
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--sl-input-border-color);
        background: transparent;
        color: inherit;
        cursor: pointer;
      }
      .icon-button[disabled] {
        opacity: 0.4;
        cursor: default;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        font-size: var(--console-text-body);
      }
      th {
        text-align: left;
        font-weight: 500;
        color: var(--console-meta-color);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border-bottom: 1px solid var(--sl-color-neutral-200);
        white-space: nowrap;
      }
      td {
        padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        border-bottom: 1px solid var(--sl-color-neutral-200);
        height: 2.875rem;
        box-sizing: border-box;
      }
      .num {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      td.amount {
        font-weight: 600;
      }
      th button {
        all: unset;
        cursor: pointer;
      }
      th button:focus-visible,
      .name button:focus-visible {
        outline: 2px solid var(--sl-color-primary-500);
        outline-offset: 2px;
      }
      .name button {
        all: unset;
        cursor: pointer;
        overflow-wrap: anywhere;
      }
      .name small {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      tr.open td {
        border-bottom: none;
      }
      .work td {
        padding-top: 0;
        height: auto;
      }
      .work ul {
        list-style: none;
        margin: 0;
        padding: 0 0 var(--sl-spacing-small) var(--sl-spacing-medium);
        border-left: 2px solid var(--sl-color-neutral-200);
      }
      .work li {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        align-items: baseline;
        padding: var(--sl-spacing-2x-small) 0;
      }
      .work li .spacer {
        flex: 1;
      }
      a {
        color: var(--sl-color-primary-600);
      }
      .muted {
        color: var(--console-meta-color);
      }
      .skeleton {
        display: block;
        height: 0.875rem;
        border-radius: 4px;
        background: var(--sl-color-neutral-200);
      }
      .empty {
        padding: var(--sl-spacing-2x-large) var(--sl-spacing-large);
        text-align: center;
      }
      .error {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium);
      }
      .review-list {
        list-style: none;
        padding: 0;
        margin: 0;
      }
      .review-list li {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        justify-content: space-between;
        padding: var(--sl-spacing-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }
      dl.facts {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 0;
        margin: 0;
      }
      dl.facts dt,
      dl.facts dd {
        margin: 0;
        padding: var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--sl-color-neutral-200);
      }
      dl.facts dt {
        color: var(--console-meta-color);
        padding-right: var(--sl-spacing-large);
      }
      .fields {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
        gap: var(--sl-spacing-small);
        margin: var(--sl-spacing-medium) 0;
      }
      .fields label {
        display: grid;
        gap: var(--sl-spacing-2x-small);
        font-size: var(--console-text-meta);
      }
      @media (max-width: 1100px) {
        /* Medium: name, estimate and state stay; share and trend move into
           the row's details line. */
        .col-share,
        .col-trend {
          display: none;
        }
      }
      @media (max-width: 767px) {
        .card {
          padding: var(--sl-spacing-medium);
        }
        .strip {
          padding-block: 0;
          margin-bottom: 12px;
        }
        .graph {
          height: 6rem;
        }
        .chart-head {
          flex-direction: column;
          gap: var(--sl-spacing-small);
        }
        .chart-tools {
          align-self: stretch;
          justify-content: space-between;
        }
        .chart-tools sl-button::part(base) {
          min-height: var(--hit, 2.75rem);
          align-items: center;
        }
        .chart-card.pending {
          min-height: 55rem;
        }
        .headline {
          margin-bottom: var(--sl-spacing-small);
        }
        .tools {
          padding-top: 12px;
        }
        .sort-toggle {
          display: block;
        }
        .pager {
          flex-basis: 100%;
          justify-content: space-between;
        }
        .icon-button {
          width: var(--hit, 2.75rem);
          height: var(--hit, 2.75rem);
        }
        select,
        input[type='search'] {
          min-height: var(--hit, 2.75rem);
        }
        thead {
          display: none;
        }
        /* Narrow: name with state on line one; amount, share and trend on
           line two. */
        tbody tr.group {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto;
          padding: var(--sl-spacing-small) 0;
          border-bottom: 1px solid var(--sl-color-neutral-200);
          min-height: var(--hit, 2.75rem);
        }
        tbody tr.group td {
          border: none;
          height: auto;
          padding: 0 var(--sl-spacing-small);
        }
        tbody tr.group .col-state {
          grid-row: 1;
          grid-column: 2;
          text-align: right;
        }
        tbody tr.group .narrow-line strong {
          color: var(--sl-color-neutral-900);
          margin-right: var(--sl-spacing-small);
        }
        tbody tr.group .narrow-trend {
          float: right;
        }
        tbody tr.group .narrow-line {
          display: block;
          grid-column: 1 / -1;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          padding-top: var(--sl-spacing-2x-small);
        }
        tbody tr.group .col-amount {
          display: none;
        }
        tbody tr.work {
          display: block;
        }
        .work td {
          display: block;
          height: auto;
        }
      }
      @media (min-width: 768px) {
        .narrow-line {
          display: none;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        * {
          transition: none !important;
          animation: none !important;
        }
      }
    `,
    pageFrameStyles,
  ];

  /** Whether the person may change budgets and reprice past usage. */
  @property({ type: Boolean }) canManageBudgets = false;

  /** Only "Apply to past usage", for a page that shows no spend itself. */
  @property({ type: Boolean }) repriceOnly = false;

  @state() private series: Region<SpendSeries> = { status: 'loading' };
  @state() private covered?: CoveredUse | null;
  /** The list price could not be read, which is not the same as none. */
  @state() private coveredFailed = false;
  private coveredKey = '';
  @state() private attention: Region<SpendAttention> = { status: 'loading' };
  @state() private groups: Region<SpendGroups> = { status: 'loading' };
  @state() private countFailed = false;
  @state() private count: SpendGroupCount | null = null;
  @state() private selection = readSelection(location.search);
  @state() private openKey: string | undefined;
  @state() private work: Region<SpendWork> = { status: 'loading' };
  @state() private activePoint: number | null = null;
  @state() private includeFees = false;
  @state() private chart: 'daily' | 'total' =
    localStorage.getItem(CHART_KEY) === 'total' ? 'total' : 'daily';
  @state() private reviewOpen = false;
  @state() private repriceOpen = false;
  @state() private repriceFrom = '';
  @state() private repriceUntil = '';
  @state() private repriceOnlyUnpriced = true;
  @state() private repricePreview: RepricePreview | null = null;
  @state() private repriceResult: RepricePreview | null = null;
  @state() private repriceError = '';
  @state() private repriceBusy = false;
  @state() private narrow = false;
  /** A missing or revoked scope leaves a single denial for the whole page. */
  @state() private denied = false;

  private releaseScope?: () => void;
  private reviewMounted = false;
  private repriceMounted = false;
  protected willUpdate(): void {
    if (this.repriceOpen) this.repriceMounted = true;
    if (this.reviewOpen) this.reviewMounted = true;
  }

  private reviewGeneration = 0;
  private groupGeneration = 0;
  private workGeneration = 0;
  private reads = new AbortController();
  private clearReview(): void {
    ++this.reviewGeneration;
    this.repricePreview = null;
    this.repriceError = '';
    this.repriceBusy = false;
  }
  /** Remember how tall the chart card is, and hold that much before it loads. */
  private keepChartRoom(): void {
    const card = this.renderRoot.querySelector<HTMLElement>('.chart-card');
    if (!card) return;
    if (!this.series.value) {
      const room = chartRoom(card.offsetWidth);
      if (room) card.style.minHeight = `${room}px`;
      return;
    }
    card.style.minHeight = '';
    // Opened amounts are this visit's choice, not the card's usual height.
    if (card.offsetHeight && !card.querySelector('details.amounts[open]'))
      localStorage.setItem(
        CHART_ROOM_KEY,
        `${card.offsetWidth}:${card.offsetHeight}`
      );
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    this.keepChartRoom();
    if (changed.has('canManageBudgets') && this.repriceOpen) {
      if (!this.canManageBudgets) {
        this.clearReview();
        this.repriceResult = null;
      } else if (
        !this.repriceBusy &&
        !this.repricePreview &&
        !this.repriceResult
      )
        void this.previewReprice();
    }
  }
  private searchTimer?: number;
  private media?: MediaQueryList;
  private onMedia = (): void => {
    this.narrow = Boolean(this.media?.matches);
  };

  connectedCallback(): void {
    super.connectedCallback();
    this.media = window.matchMedia?.('(max-width: 767px)');
    this.media?.addEventListener?.('change', this.onMedia);
    this.onMedia();
    this.releaseScope = bindSpendScope(
      () => {
        this.loadAll();
        const since = new URLSearchParams(location.search).get('reprice');
        if (since && validFilterDate(since)) this.openReprice(since);
      },
      () => this.clearScope()
    );
  }

  private clearScope(): void {
    this.clearReview();
    this.reviewOpen = false;
    this.repriceResult = null;
    this.repriceOpen = false;
    this.reads.abort();
    window.clearTimeout(this.searchTimer);
    this.openKey = undefined;
    this.attention = { status: 'loading' };
    this.series = { status: 'loading' };
    this.groups = { status: 'loading' };
    this.work = { status: 'loading' };
    this.count = null;
    this.denied = true;
  }

  disconnectedCallback(): void {
    this.releaseScope?.();
    this.clearScope();
    this.media?.removeEventListener?.('change', this.onMedia);
    super.disconnectedCallback();
  }

  private get period(): SpendSelection {
    return periodOf(this.selection);
  }

  private get groupQuery(): GroupQuery {
    return groupQueryOf(this.selection);
  }

  /** Paint a scoped cached answer at once, then refresh it. */
  private cached<T>(
    resource: string,
    filters: Record<string, string | number>,
    load: (signal: AbortSignal) => Promise<T>,
    set: (region: Region<T>) => void,
    previous?: T
  ): void {
    const signal = this.reads.signal;
    const { hit, refresh } = readSpend(signal, resource, filters, load);
    const shown = hit ?? previous;
    set(
      shown === undefined
        ? { status: 'loading' }
        : { status: 'ready', value: shown }
    );
    refresh.then(
      (value) => {
        if (!signal.aborted) set({ status: 'ready', value });
      },
      () => {
        if (!signal.aborted) set({ status: 'error', value: shown });
      }
    );
  }

  private periodFilters(): Record<string, string> {
    return periodFilters(this.period);
  }

  private loadAll(): void {
    this.reads.abort();
    this.reads = new AbortController();
    this.denied = false;
    if (this.repriceOnly) return;
    this.loadSeries();
    this.loadAttention();
    this.loadGroups();
  }

  private loadSeries(): void {
    this.cached(
      'spend.series',
      this.periodFilters(),
      (signal) => getSpendSeries(this.period, signal),
      (region) => {
        this.series = region;
        if (region.value) this.loadCovered(region.value);
      },
      this.series.value
    );
  }

  /** The list price of covered use, once the page itself is on screen. */
  private loadCovered(series: SpendSeries): void {
    const key = [series.window.start, series.window.end].join();
    if (this.coveredKey === key) return;
    this.coveredKey = key;
    this.covered = undefined;
    this.coveredFailed = false;
    if (!series.volume?.subscription_requests) return;
    this.cached(
      'spend.covered',
      this.periodFilters(),
      (signal) => getCoveredUse(series.window, signal),
      (region) => {
        if (this.coveredKey !== key) return;
        this.coveredFailed = region.status === 'error';
        if (region.value !== undefined) this.covered = region.value;
      },
      undefined
    );
  }

  private loadAttention(): void {
    this.cached(
      'spend.attention',
      this.periodFilters(),
      (signal) => getSpendAttention(this.period, signal),
      (region) => (this.attention = region),
      this.attention.value
    );
  }

  private loadGroups(): void {
    const generation = ++this.groupGeneration;
    ++this.workGeneration;
    if (this.selection.dimension === 'pull_request') return;
    const query = this.groupQuery;
    const filters = groupFilters(this.selection);
    const only = this.selection.only;
    let opened = false;
    this.openKey = undefined;
    this.cached(
      'spend.groups',
      filters,
      (signal) =>
        getSpendGroups(query, signal).then((page) =>
          only
            ? { ...page, groups: page.groups.filter((g) => g.key === only.key) }
            : page
        ),
      (region) => {
        if (generation !== this.groupGeneration) return;
        this.groups = region;
        // A link to one group is about its work, so show that at once.
        const group = only && region.value?.groups[0];
        if (group && !opened) {
          opened = true;
          this.openKey = group.key ?? '';
          this.loadWork(group.key, 0);
        }
      }
    );
    if (!only) this.loadCount(generation);
  }

  private loadCount(generation: number): void {
    const query = this.groupQuery;
    const countFilters = {
      ...this.periodFilters(),
      dimension: query.dimension,
      search: query.search ?? '',
      offset: 0,
      sort: '',
    };
    this.countFailed = false;
    this.count = null;
    this.cached(
      'spend.groups.count',
      countFilters,
      (signal) => countSpendGroups(query, signal),
      (region) => {
        if (generation !== this.groupGeneration) return;
        this.countFailed = region.status === 'error';
        this.count = region.status === 'ready' ? region.value : null;
      }
    );
  }

  private showAll(): void {
    this.clearScopeFilter();
    this.update_({ search: '' });
    this.loadGroups();
  }

  /** Drop the one flow, agent or model a link named. */
  private clearScopeFilter(): void {
    if (!this.selection.only) return;
    this.selection = { ...this.selection, only: undefined };
    replaceListFilters({ flow: null, flow_id: null, agent: null, model: null });
  }

  private update_(patch: Partial<Selection>): void {
    const next = { ...this.selection, ...patch };
    if (!('offset' in patch)) next.offset = 0;
    this.selection = next;
    replaceListFilters({
      // Exact dates stay in the URL the way the link wrote them.
      ...(next.dates
        ? {}
        : {
            range: next.month ? null : (next.range ?? null),
            month: next.month ?? null,
          }),
      group: next.dimension === 'person' ? null : next.dimension,
      q: next.search || null,
      sort: next.sort === 'amount' ? null : next.sort,
      page: next.offset ? String(next.offset / PAGE_SIZE + 1) : null,
    });
  }

  private onPeriod(event: Event): void {
    const value = (event.target as HTMLSelectElement).value;
    if (value === 'dates') return;
    replaceListFilters({
      start: null,
      end: null,
      start_date: null,
      end_date: null,
      as_of: null,
      project_id: null,
    });
    const chosen = value.startsWith('month:')
      ? { month: value.slice(6), range: undefined }
      : { range: value as SpendRange, month: undefined };
    this.update_({ ...chosen, dates: undefined, notice: undefined });
    this.loadAll();
  }

  private onDimension(event: Event): void {
    const dimension = (event.target as HTMLSelectElement).value as
      SpendDimension | 'pull_request';
    this.clearScopeFilter();
    this.update_({ dimension, search: '' });
    if (dimension !== 'pull_request')
      replaceListFilters({ pr: null, project_id: null });
    this.loadGroups();
  }

  private onSearch(event: Event): void {
    const value = (event.target as HTMLInputElement).value;
    window.clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => {
      this.update_({ search: value.trim() });
      this.loadGroups();
    }, 200);
  }

  private page(step: number): void {
    const offset = Math.max(0, this.selection.offset + step * PAGE_SIZE);
    this.update_({ offset });
    this.loadGroups();
  }

  private toggleSort(): void {
    this.update_({
      sort: this.selection.sort === 'amount' ? 'name' : 'amount',
    });
    this.loadGroups();
  }

  private toggleGroup(group: SpendGroup): void {
    const id = group.key ?? '';
    if (this.openKey === id) {
      this.openKey = undefined;
      return;
    }
    this.openKey = id;
    this.loadWork(group.key, 0);
  }

  private loadWork(key: string | null, offset: number): void {
    const generation = ++this.workGeneration;
    const previous = offset ? this.work.value : undefined;
    this.cached(
      'spend.work',
      {
        ...this.periodFilters(),
        dimension: this.selection.dimension as SpendDimension,
        key: key ?? '',
        offset,
      },
      (signal) =>
        getSpendWork(
          {
            ...this.period,
            dimension: this.selection.dimension as SpendDimension,
            key,
            offset,
          },
          signal
        ),
      (region) => {
        if (generation !== this.workGeneration) return;
        if (region.status === 'ready' && previous && offset)
          region = {
            ...region,
            value: {
              ...region.value,
              units: [...previous.units, ...region.value.units],
            },
          };
        this.work = region;
      },
      previous
    );
  }

  openReprice(since?: string, through?: string): void {
    if (this.reads.signal.aborted || !currentConsoleSession()) return;
    const series = this.series.value;
    const today = through ?? new Date().toISOString().slice(0, 10);
    const from = since ?? series?.window.start.slice(0, 10) ?? today;
    const limit = new Date(Date.parse(from + 'T00:00:00Z'));
    // Inclusive of both dates, so the default never exceeds the server cap.
    limit.setUTCDate(limit.getUTCDate() + REPRICE_MAX_DAYS - 1);
    const until =
      limit.toISOString().slice(0, 10) < today
        ? limit.toISOString().slice(0, 10)
        : today;
    this.repriceFrom = from;
    this.repriceUntil = until;
    this.repriceOnlyUnpriced = true;
    this.repricePreview = null;
    this.repriceResult = null;
    this.repriceError = '';
    this.repriceOpen = true;
    // The dry run only reads, so the review opens with its numbers.
    if (this.canManageBudgets) void this.previewReprice();
  }

  private repriceBody(dryRun: boolean): Parameters<typeof repricePastUsage>[0] {
    const end = new Date(Date.parse(this.repriceUntil + 'T00:00:00Z'));
    end.setUTCDate(end.getUTCDate() + 1);
    return {
      start_date: this.repriceFrom + 'T00:00:00Z',
      end_date: end.toISOString(),
      only_unpriced: this.repriceOnlyUnpriced,
      dry_run: dryRun,
      preview: dryRun ? undefined : (this.repricePreview ?? undefined),
    };
  }

  /** Days in the reprice window, inclusive of both dates. */
  private repriceDays(): number {
    const from = Date.parse(this.repriceFrom + 'T00:00:00Z');
    const until = Date.parse(this.repriceUntil + 'T00:00:00Z');
    if (Number.isNaN(from) || Number.isNaN(until)) return 0;
    return Math.round((until - from) / 86_400_000) + 1;
  }

  private async previewReprice(): Promise<void> {
    const days = this.repriceDays();
    if (days < 1) {
      this.repriceError = 'Pick an end date on or after the start date.';
      return;
    }
    if (days > REPRICE_MAX_DAYS) {
      this.repriceError = `Pick at most ${REPRICE_MAX_DAYS} days, then apply the rest separately.`;
      return;
    }
    if (!this.canManageBudgets || this.repriceBusy) return;
    const generation = ++this.reviewGeneration;
    const session = currentConsoleSession();
    this.repriceBusy = true;
    this.repriceError = '';
    try {
      const result = await repricePastUsage(this.repriceBody(true));
      if (
        generation !== this.reviewGeneration ||
        currentConsoleSession()?.cache !== session?.cache
      )
        return;
      this.repricePreview = result;
    } catch (error) {
      if (generation !== this.reviewGeneration) return;
      this.repriceError =
        error instanceof Error
          ? error.message
          : 'Could not load Apply to past usage.';
    } finally {
      if (generation === this.reviewGeneration) this.repriceBusy = false;
    }
  }

  private async applyReprice(): Promise<void> {
    if (
      !this.repricePreview?.preview_token ||
      this.repricePreview.rows_examined === 0 ||
      this.repricePreview.rows_examined === this.repricePreview.rows_skipped
    )
      return;
    if (!this.canManageBudgets || this.repriceBusy) return;
    const generation = ++this.reviewGeneration;
    const session = currentConsoleSession();
    this.repriceBusy = true;
    this.repriceError = '';
    try {
      const result = await repricePastUsage(this.repriceBody(false));
      if (
        generation !== this.reviewGeneration ||
        currentConsoleSession()?.cache !== session?.cache
      )
        return;
      this.repriceResult = result;
      currentConsoleSession()?.cache.invalidate(
        'spend.series',
        'spend.groups',
        'spend.groups.count',
        'spend.attention',
        'spend.work',
        'traffic.page',
        'traffic.coverage',
        'traffic.count',
        'console.inbox',
        'console.inbox.count',
        'console.home.inbox',
        'work.case',
        'budgets'
      );
      if (session) {
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        void refreshInboxCount();
      }
      replaceListFilters({ reprice: null, reprice_model: null });
      this.loadAll();
      this.dispatchEvent(new CustomEvent('past-usage-applied'));
    } catch (error) {
      if (generation !== this.reviewGeneration) return;
      this.repricePreview = null;
      if (error instanceof SpendReadError && error.status === 409) {
        this.repriceError = 'Review the change again.';
      } else {
        this.repriceError =
          error instanceof Error
            ? error.message
            : 'Could not verify yet. Check again.';
      }
    } finally {
      if (generation === this.reviewGeneration) this.repriceBusy = false;
    }
  }

  // ---- render ----

  private renderStrip() {
    const budgets = this.attention.value?.budgets ?? [];
    const first = budgets[0];
    if (!first) return nothing;
    const reached = first.level === 'limit' && first.limit_usd != null;
    const more = budgets.length - 1;
    return html`<div class="strip" role="status">
      <sl-icon name="bell" aria-hidden="true"></sl-icon>
      <p>
        ${
          reached
            ? `Budget limit reached at ${formatUsd(first.limit_usd!)}.`
            : `Budget warning at ${formatUsd(first.threshold_usd ?? 0)}.`
        }
        ${more ? `${more} more ${more === 1 ? 'budget' : 'budgets'} crossed.` : nothing}
      </p>
      <sl-button
        variant="text"
        size="small"
        @click=${() => (this.reviewOpen = true)}
        >Review</sl-button
      >
    </div>`;
  }

  /** Prices are settled on the Pricing tab; here they only qualify the total. */
  private renderMissingPrices() {
    const count = this.attention.value?.price_gaps.length ?? 0;
    if (!count) return nothing;
    return html`<p class="meta missing-prices">
      ${count} ${count === 1 ? 'model' : 'models'} had requests without a price
      in this period, so this total reads low.
      <a href="/console/spend/pricing?show=missing"
        >${this.attention.value?.can_set_prices ? 'Set missing prices' : 'See which'}</a
      >
    </p>`;
  }

  private periodOptions(window?: SpendSeries['window']) {
    const now = new Date();
    const months: { value: string; label: string }[] = [];
    for (let back = 1; back <= 3; back++) {
      const date = new Date(
        Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - back, 1)
      );
      const value = date.toISOString().slice(0, 7);
      months.push({
        value: 'month:' + value,
        label: date.toLocaleDateString('en-GB', {
          month: 'long',
          year:
            date.getUTCFullYear() === now.getUTCFullYear()
              ? undefined
              : 'numeric',
          timeZone: 'UTC',
        }),
      });
    }
    const { dates } = this.selection;
    const current = dates
      ? 'dates'
      : this.selection.month
        ? 'month:' + this.selection.month
        : (this.selection.range ?? 'period');
    const periodLabel =
      window && window.range === 'period' && !this.selection.month
        ? window.label
        : 'Budget period';
    if (
      this.selection.month &&
      !months.some((m) => m.value === current) &&
      window
    )
      months.push({ value: current, label: window.label });
    return html`<select
      class="page-select"
      aria-label="Period"
      .value=${current}
      @change=${this.onPeriod}
    >
      ${dates ? html`<option value="dates" selected>${datesLabel(dates)}</option>` : nothing}
      ${RANGES.map(
        (r) =>
          html`<option value=${r.value} ?selected=${current === r.value}>
            ${r.value === 'period' ? periodLabel : r.label}
          </option>`
      )}
      ${months.map(
        (m) =>
          html`<option value=${m.value} ?selected=${current === m.value}>
            ${m.label}
          </option>`
      )}
    </select>`;
  }

  private renderFees(value: SpendSeries) {
    const fees = value.subscription_fees;
    if (!fees) return nothing;
    const estimate = this.covered?.api_equivalent_cost;
    return html`<div class="fee-metrics" aria-label="Cost summary metrics">
      <div>
        Total cost<strong class="fee-figure"
          >${formatUsd(value.total_cost ?? value.total + fees.total)}</strong
        >
        <span class="fee-detail"
          >${formatUsd(value.total)} metered + ${formatUsd(fees.total)}
          fees</span
        >
      </div>
      <div>
        Metered spend<strong class="fee-figure"
          >${formatUsd(value.total)}</strong
        >
        <span class="fee-detail">Budgets apply to metered spend.</span>
      </div>
      <div>
        Subscription fees<strong class="fee-figure"
          >${formatUsd(fees.total)}</strong
        >${feeDetails(fees)}
      </div>
      ${value.volume?.subscription_requests ? html`<div>API-equivalent cost (estimate)<strong class="fee-figure">${estimate == null ? '—' : formatUsd(estimate)}</strong>${feeComparison(estimate, fees)}</div>` : nothing}
    </div>`;
  }

  private renderChart() {
    const region = this.series;
    const value = region.value;
    const head = html`<div class="chart-head">
      <h2>
        Spend over
        time${this.selection.only ? html`<small class="meta"> · Whole account</small>` : nothing}
      </h2>
      <div class="chart-tools">
        ${
          value?.subscription_fees
            ? html`<label class="fee-toggle"
                ><input
                  type="checkbox"
                  .checked=${this.includeFees}
                  @change=${() => {
                    this.includeFees = !this.includeFees;
                    if (this.includeFees) this.chooseChart('daily');
                  }}
                />Include subscription fees</label
              >`
            : nothing
        }
        <sl-button-group label="Amounts in the chart">
          ${(
            [
              ['daily', 'Daily'],
              ['total', 'Total so far'],
            ] as const
          ).map(
            ([mode, label]) =>
              html`<sl-button
                size="small"
                variant=${this.chart === mode ? 'primary' : 'default'}
                ?outline=${this.chart === mode}
                aria-pressed=${this.chart === mode}
                @click=${() => this.chooseChart(mode)}
                >${label}</sl-button
              >`
          )}
        </sl-button-group>
        ${this.periodOptions(value?.window)}
      </div>
    </div>`;
    if (region.status === 'error' && !value)
      return html`<section class="card" aria-label="Spend over time">
        ${head}${this.renderError(region, () => this.loadSeries())}
      </section>`;
    return html`<section
      class="card chart-card ${value ? '' : 'pending'}"
      aria-label="Spend over time"
      aria-busy=${region.value === undefined && region.status === 'loading' ? 'true' : 'false'}
    >
      ${head} ${value ? this.renderFees(value) : nothing}
      <div class="headline">
        ${
          value
            ? html`${value.subscription_fees ? html`<strong>${value.volume?.subscription_requests ? 'Subscription workload' : 'Metered activity'}</strong>` : html`<span class="total">${formatUsd(value.total)} <small>est.</small></span>`}
                ${this.renderVolume(value)}
                ${this.includeFees ? html`<span class="meta">Subscription fees (accrued) · ${formatUsd(value.subscription_fees?.total ?? 0)}</span>` : nothing}
                <span class="meta">${this.limitText(value)}</span>
                ${this.renderDayPicker(value)}
                ${
                  value.unpriced_requests
                    ? html`<span class="meta"
                        >Partial estimate ·
                        ${value.unpriced_requests.toLocaleString()} requests
                        without a price</span
                      >`
                    : nothing
                }`
            : html`<span
                class="skeleton"
                style="width: 12rem; height: 1.5rem"
              ></span>`
        }
      </div>
      ${value ? this.renderGraph(value) : html`<div class="graph"></div>`}
      ${value ? this.renderAmounts(value) : nothing}
    </section>`;
  }

  /** What the amount was for, and the use it does not contain. */
  private renderVolume(series: SpendSeries) {
    const volume = series.volume;
    if (!volume?.requests) return nothing;
    const figures = (requests: number, tokens: number): string =>
      `${formatCount(requests)} ${requests === 1 ? 'request' : 'requests'}, ${formatCount(tokens)} tokens`;
    const covered = volume.subscription_requests;
    // The list price is a read of its own. Say so instead of adding it later.
    const list = this.covered
      ? listPriceText(this.covered)
      : this.coveredFailed
        ? 'list price not available'
        : this.covered === undefined
          ? 'list price loading…'
          : '';
    return html`<span
        class="meta"
        title=${`${volume.requests.toLocaleString()} requests, ${volume.tokens.toLocaleString()} tokens`}
        >${figures(volume.requests, volume.tokens)}</span
      >${
        covered
          ? html`<span class="meta covered" data-testid="covered-use"
              ><strong>Covered by subscription</strong>, outside metered spend ·
              ${figures(covered, volume.subscription_tokens)}${list ? `, ${list}` : ''}</span
            >`
          : nothing
      }`;
  }

  private limitText(series: SpendSeries): string {
    if (!series.limit) return series.limit_note ?? '';
    const left =
      series.remaining_usd !== null && series.remaining_usd >= 0
        ? `${formatUsd(series.remaining_usd)} left`
        : `${formatUsd(Math.abs(series.remaining_usd ?? 0))} over`;
    const note = series.limit_note ? `. ${series.limit_note}` : '';
    return `${left} · ${series.limit.label} ${formatUsd(series.limit.limit_usd)}${note}`;
  }

  private chooseChart(mode: 'daily' | 'total'): void {
    if (mode === 'total') this.includeFees = false;
    this.chart = mode;
    this.activePoint = null;
    localStorage.setItem(CHART_KEY, mode);
  }

  /** The breakdown of one UTC day. */
  private openDay(date: string): void {
    const start = date.slice(0, 10) + 'T00:00:00Z';
    const until = new Date(start);
    until.setUTCDate(until.getUTCDate() + 1);
    const query = new URL(
      investigationHref(
        'spend',
        'custom',
        investigationClock(),
        { startDate: start, endDate: until.toISOString() },
        requestScope()
      ),
      location.origin
    ).search;
    Router.go('/console/spend/breakdowns' + query);
  }

  /** The days that cost something, the most expensive first. */
  private renderDayPicker(series: SpendSeries) {
    const days = series.points
      .filter((p) => (p.amount ?? 0) > 0)
      .sort((a, b) => (b.amount ?? 0) - (a.amount ?? 0));
    if (!days.length) return nothing;
    return html`<select
      class="days page-select"
      aria-label="Investigate one day"
      @change=${(event: Event) => {
        const field = event.target as HTMLSelectElement;
        const day = field.value;
        field.value = '';
        if (day) this.openDay(day);
      }}
    >
      <option value="">Investigate day…</option>
      ${days.map(
        (p) =>
          html`<option value=${p.date}>
            ${shortDate(p.date)} · ${formatUsd(p.amount ?? 0)}
          </option>`
      )}
    </select>`;
  }

  private renderGraph(series: SpendSeries) {
    const daily = this.chart === 'daily';
    const width = 1000;
    const height = 160;
    // Room for the amounts, also where the chart is a phone wide.
    const left = this.narrow ? 160 : 56;
    const bottom = 22;
    const values = series.points.map((p) =>
      daily ? (p.cumulative === null ? null : (p.amount ?? 0)) : p.cumulative
    );
    // The limit is for the whole period, so it has no place among single days.
    const limit = daily ? 0 : (series.limit?.limit_usd ?? 0);
    const charges = series.points.map((point) =>
      this.includeFees && daily ? (point.subscription_fees ?? 0) : 0
    );
    const peak = Math.max(
      limit,
      ...values.map((v, i) => (v ?? 0) + charges[i]),
      0.01
    );
    const step = niceStep(peak, 3);
    // As few round steps as cover the peak, so a limit sits on the top line.
    const steps = Math.max(1, Math.ceil(peak / step - 1e-9));
    const top = step * steps;
    const n = Math.max(series.points.length - 1, 1);
    const slot = (width - left) / Math.max(series.points.length, 1);
    const x = (index: number): number =>
      daily ? left + slot * (index + 0.5) : left + ((width - left) * index) / n;
    const y = (amount: number): number =>
      (height - bottom) * (1 - amount / top);
    const runs = daily ? [] : lineRuns(values);
    const tickCount = this.narrow ? 3 : 6;
    const ticks = new Set<number>();
    for (let t = 0; t < tickCount; t++)
      ticks.add(Math.round((n * t) / Math.max(tickCount - 1, 1)));
    let last = -1;
    series.points.forEach((p, index) => {
      if (p.cumulative !== null) last = index;
    });
    const active = this.activePoint;
    const activePoint = active !== null ? series.points[active] : undefined;
    const label = `${daily ? 'Spend per day' : 'Cumulative spend'}, ${series.window.label}. ${formatUsd(series.total)} estimated${
      series.limit ? `, ${this.limitText(series)}` : ''
    }. Use the arrow keys to read each day${daily ? ' and Enter to open it' : ''}.`;
    return html`<div
      class="graph"
      tabindex="0"
      role="img"
      aria-label=${label}
      @keydown=${(event: KeyboardEvent) => this.onGraphKey(event, last)}
      @pointermove=${(event: PointerEvent) => this.onGraphPointer(event, n, left, width)}
      @click=${(event: PointerEvent) => {
        // A finger first reads the amount; a second tap opens the day.
        const read = this.activePoint;
        this.onGraphPointer(event, n, left, width);
        if (event.pointerType !== 'touch' || read === this.activePoint)
          this.openActiveDay();
      }}
      @pointerleave=${() => (this.activePoint = null)}
      @blur=${() => (this.activePoint = null)}
    >
      <svg
        viewBox="0 0 ${width} ${height}"
        preserveAspectRatio="none"
        aria-hidden="true"
      >
        ${Array.from({ length: steps + 1 }, (_, i) => {
          const amount = (top * i) / steps;
          return svg`<line class="grid" x1=${left} x2=${width} y1=${y(amount)} y2=${y(amount)}></line>`;
        })}
        ${
          series.limit && !daily
            ? svg`<line class="limit" x1=${left} x2=${width} y1=${y(limit)} y2=${y(limit)}></line>`
            : nothing
        }
        ${
          daily
            ? values.map((v, index) =>
                v
                  ? svg`<rect class="bar ${active === index ? 'active' : ''}" x=${x(index) - slot * 0.35} width=${slot * 0.7} y=${Math.min(y(v), height - bottom - 1)} height=${Math.max(height - bottom - y(v), 1)}></rect>`
                  : nothing
              )
            : nothing
        }
        ${charges.map((charge, i) => (charge ? svg`<rect class="fee-bar" x=${x(i) - slot * 0.35} width=${slot * 0.7} y=${y((values[i] ?? 0) + charge)} height=${y(0) - y(charge)}></rect>` : nothing))}
        ${runs.map((run) =>
          run.values.length === 1
            ? svg`<circle cx=${x(run.start)} cy=${y(run.values[0])} r="2" fill="currentColor"></circle>`
            : svg`<polyline class="line" points=${run.values
                .map((v, i) => `${x(run.start + i)},${y(v)}`)
                .join(' ')}></polyline>`
        )}
        ${
          !daily && activePoint && activePoint.cumulative !== null
            ? svg`<line class="grid" x1=${x(active!)} x2=${x(active!)} y1="0" y2=${height - bottom}></line>`
            : nothing
        }
      </svg>
      <svg
        viewBox="0 0 ${width} ${height}"
        preserveAspectRatio="none"
        aria-hidden="true"
        style="position:absolute;inset:0;pointer-events:none"
      >
        ${
          last >= 0 && !daily
            ? svg`<circle cx=${x(last)} cy=${y(values[last] ?? 0)} r="4" fill="var(--sl-color-neutral-900)" vector-effect="non-scaling-stroke"></circle>`
            : nothing
        }
      </svg>
      ${Array.from({ length: steps + 1 }, (_, i) => {
        const amount = (top * i) / steps;
        return html`<span
          class="axis"
          style="position:absolute;left:0;top:calc(${(y(amount) / height) * 100}% - 0.5em);font-size:12px;color:var(--console-meta-color)"
          >${formatUsd(amount).replace(/\.00$/, '')}</span
        >`;
      })}
      ${[...ticks].map(
        (index) =>
          html`<span
            style="position:absolute;bottom:0;left:${((index === 0 ? left : index === n ? width : x(index)) / width) * 100}%;transform:translateX(${index === 0 ? '0' : index === n ? '-100%' : '-50%'});font-size:12px;white-space:nowrap;color:var(--console-meta-color)"
            >${shortDate(series.points[index]?.date ?? '')}</span
          >`
      )}
      ${
        activePoint
          ? html`<span
              class="tip"
              role="status"
              style="left:${(x(active!) / width) * 100}%"
              >${shortDate(activePoint.date)} ·
              ${
                activePoint.cumulative === null
                  ? 'No data yet'
                  : `${formatUsd(activePoint.amount ?? 0)} that day · ${formatUsd(activePoint.cumulative)} so far`
              }${this.includeFees && activePoint.subscription_fees != null ? html` · ${formatUsd(activePoint.subscription_fees)} fees` : nothing}</span
            >`
          : nothing
      }
    </div>`;
  }

  private openActiveDay(): void {
    const point =
      this.activePoint === null
        ? undefined
        : this.series.value?.points[this.activePoint];
    if (this.chart === 'daily' && point?.amount) this.openDay(point.date);
  }

  private onGraphKey(event: KeyboardEvent, last: number): void {
    const points = this.series.value?.points ?? [];
    if (!points.length) return;
    let next = this.activePoint ?? Math.max(last, 0);
    if (event.key === 'ArrowRight')
      next = Math.min(points.length - 1, next + 1);
    else if (event.key === 'ArrowLeft') next = Math.max(0, next - 1);
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = Math.max(last, 0);
    else if (event.key === 'Escape') {
      this.activePoint = null;
      return;
    } else if (event.key === 'Enter') {
      this.openActiveDay();
      return;
    } else return;
    event.preventDefault();
    this.activePoint = next;
  }

  private onGraphPointer(
    event: PointerEvent,
    n: number,
    left: number,
    width: number
  ): void {
    const box = (event.currentTarget as HTMLElement).getBoundingClientRect();
    if (!box.width) return;
    const ratio = ((event.clientX - box.left) / box.width) * width;
    const across = (ratio - left) / (width - left);
    const index =
      this.chart === 'daily'
        ? Math.floor(across * (n + 1))
        : Math.round(across * n);
    this.activePoint = Math.min(Math.max(index, 0), n);
  }

  private renderAmounts(series: SpendSeries) {
    return html`<details class="amounts">
      <summary>Daily amounts</summary>
      <table>
        <thead>
          <tr>
            <th>Day</th>
            <th class="num">USD est.</th>
            ${this.includeFees ? html`<th class="num">Subscription fees</th>` : nothing}
            <th class="num">So far</th>
            <th class="num">Requests</th>
          </tr>
        </thead>
        <tbody>
          ${series.points
            .filter((p) => p.cumulative !== null)
            .map(
              (p) =>
                html`<tr>
                  <td>${shortDate(p.date)}</td>
                  <td class="num">${formatUsd(p.amount ?? 0)}</td>
                  ${this.includeFees ? html`<td class="num">${formatUsd(p.subscription_fees ?? 0)}</td>` : nothing}
                  <td class="num">${formatUsd(p.cumulative ?? 0)}</td>
                  <td class="num">
                    ${p.requests.toLocaleString()}${
                      p.unpriced
                        ? html` <span class="muted"
                            >(${p.unpriced} no price)</span
                          >`
                        : nothing
                    }
                  </td>
                </tr>`
            )}
        </tbody>
      </table>
    </details>`;
  }

  private renderError<T>(region: Region<T>, retry: () => void) {
    if (region.status !== 'error') return nothing;
    return html`<div class="error" role="alert">
      <span>Could not load Spend.</span>
      <sl-button size="small" @click=${retry}>Retry</sl-button>
    </div>`;
  }

  private dimensionInfo() {
    return DIMENSIONS.find((d) => d.value === this.selection.dimension)!;
  }

  private renderTools() {
    const info = this.dimensionInfo();
    const shown = this.groups.value?.groups.length ?? 0;
    const offset = this.selection.offset;
    const hasMore = this.groups.value?.has_more ?? false;
    return html`<div class="tools page-bar">
      <label
        ><span class="group-word">Group by</span>
        <select
          aria-label="Group by"
          .value=${info.value}
          @change=${this.onDimension}
        >
          ${DIMENSIONS.map(
            (d) =>
              html`<option value=${d.value} ?selected=${d.value === info.value}>
                ${d.label}
              </option>`
          )}
        </select></label
      >
      ${
        this.selection.only
          ? html`<span data-testid="only"
                >Only
                ${this.groups.value?.groups[0]?.label ?? 'one ' + info.label.toLowerCase()}</span
              >
              <button class="sort-toggle" @click=${() => this.showAll()}>
                Show all ${info.plural}
              </button>`
          : html`<input
              type="search"
              aria-label="Search ${info.plural}"
              placeholder="Search ${info.plural}"
              .value=${this.selection.search}
              @input=${this.onSearch}
            />`
      }
      ${
        info.value === 'pull_request' || this.selection.only
          ? nothing
          : html`<page-filters
                ><button
                  class="sort-toggle"
                  aria-label="Sort ${info.plural}"
                  @click=${this.toggleSort}
                >
                  ${this.selection.sort === 'amount' ? 'Highest first' : 'A to Z'}
                </button>
                ${this.selection.dates ? nothing : pinControl('spend', { group: this.selection.dimension, range: this.selection.range ?? 'period', month: this.selection.month, sort: this.selection.sort })}</page-filters
              >
              <div class="pager" aria-live="polite">
                <span
                  >${this.groups.value ? rangeLabel(offset, shown, this.count, info.plural, info.label.toLowerCase()) : this.groups.status === 'error' ? nothing : `Loading ${info.plural}…`}
                  ${this.countFailed ? html`Count unavailable. <button @click=${() => this.loadCount(this.groupGeneration)}>Retry</button>` : nothing}</span
                >
                <button
                  class="icon-button"
                  aria-label="Previous page"
                  ?disabled=${offset === 0}
                  @click=${() => this.page(-1)}
                >
                  <sl-icon name="chevron-left" aria-hidden="true"></sl-icon>
                </button>
                <button
                  class="icon-button"
                  aria-label="Next page"
                  ?disabled=${!hasMore}
                  @click=${() => this.page(1)}
                >
                  <sl-icon name="chevron-right" aria-hidden="true"></sl-icon>
                </button>
              </div>`
      }
    </div>`;
  }

  private get personFees() {
    return this.selection.dimension === 'person'
      ? this.series.value?.subscription_fees
      : null;
  }

  private renderSeatCharges() {
    const fees = this.personFees;
    if (!fees || (!fees.by_user.length && !fees.unassigned)) return nothing;
    return html`<details class="card amounts">
      <summary>
        Fees by
        person${fees.unassigned ? html` · Unassigned seats ${formatUsd(fees.unassigned)}` : nothing}
      </summary>
      <table>
        <thead>
          <tr>
            <th>Person</th>
            <th class="num">Subscription fees</th>
          </tr>
        </thead>
        <tbody>
          ${fees.by_user.map(
            (user) =>
              html`<tr>
                <td>${user.name || 'Account member'}</td>
                <td class="num">${formatUsd(user.amount)}</td>
              </tr>`
          )}
          ${
            fees.unassigned
              ? html`<tr>
                  <td>Unassigned seats</td>
                  <td class="num">${formatUsd(fees.unassigned)}</td>
                </tr>`
              : nothing
          }
        </tbody>
      </table>
    </details>`;
  }

  private renderGroups() {
    if (this.selection.dimension === 'pull_request') {
      const { month, range, dates } = this.selection;
      const link = new URLSearchParams(location.search);
      const gap = this.attention.value?.price_gaps[0];
      const period = new URLSearchParams({ ...(dates ?? {}) });
      for (const v of link.getAll('project_id')) period.append('project_id', v);
      return html`${dates ? html`<p>Pull requests, ${datesLabel(dates)}.</p>` : nothing}<pull-request-spend
          .fixHref=${gap?.fix_href ? fixPriceHref(gap, location.pathname + location.search) : ''}
          .period=${dates ? period.toString() : month ? 'month=' + month : 'range=' + (range ?? 'period')}
          .query=${this.selection.search}
        ></pull-request-spend>`;
    }
    const region = this.groups;
    const info = this.dimensionInfo();
    const value = region.value;
    if (region.status === 'error' && !value)
      return html`<section class="card">
        ${this.renderError(region, () => this.loadGroups())}
      </section>`;
    if (region.status === 'ready' && !value!.groups.length) {
      if (this.selection.only)
        return html`<section class="card empty">
          <p>This ${info.label.toLowerCase()} has no spend in this period.</p>
        </section>`;
      if (this.selection.search)
        return html`<section class="card empty">
          <p>No ${info.plural} match “${this.selection.search}”.</p>
        </section>`;
      return html`<section class="card empty">
        <p>Metered calls will show what each run costs.</p>
        <sl-button href=${consoleHref('/console/ai-models')}
          >Open Models</sl-button
        >
      </section>`;
    }
    const sortLabel =
      this.selection.sort === 'amount' ? 'USD est. ↓' : 'USD est.';
    return html`<section
      class="card"
      style="padding: 0"
      aria-busy=${region.value === undefined && region.status === 'loading' ? 'true' : 'false'}
    >
      <table aria-label="Spend by ${info.label.toLowerCase()}">
        <thead>
          <tr>
            <th scope="col">
              <button
                @click=${this.toggleSort}
                aria-label="Sort by name"
                aria-pressed=${this.selection.sort === 'name' ? 'true' : 'false'}
              >
                ${info.label}${this.selection.sort === 'name' ? ' ↑' : ''}
              </button>
            </th>
            <th scope="col" class="num">
              <button
                @click=${this.toggleSort}
                aria-label="Sort by amount"
                aria-pressed=${this.selection.sort === 'amount' ? 'true' : 'false'}
              >
                ${sortLabel}
              </button>
            </th>
            ${this.personFees ? html`<th scope="col" class="num">Subscription fees</th>` : nothing}
            <th scope="col" class="num col-share">Share</th>
            <th scope="col" class="num col-trend">Trend vs prior</th>
            <th scope="col">State</th>
          </tr>
        </thead>
        <tbody>
          ${
            value
              ? repeat(
                  value.groups,
                  (g) => g.key ?? '',
                  (g) => this.renderGroupRow(g)
                )
              : Array.from(
                  { length: 6 },
                  () =>
                    html`<tr>
                      <td>
                        <span class="skeleton" style="width: 9rem"></span>
                      </td>
                      <td class="num">
                        <span
                          class="skeleton"
                          style="width: 4rem; margin-left: auto"
                        ></span>
                      </td>
                      <td class="col-share"></td>
                      <td class="col-trend"></td>
                      <td></td>
                    </tr>`
                )
          }
        </tbody>
      </table>
      ${region.status === 'error' ? this.renderError(region, () => this.loadGroups()) : nothing}
    </section>`;
  }

  /** The same period, split by the flows whose runs share one row here. */
  private byFlowHref(): string {
    const params = new URLSearchParams(location.search);
    for (const key of ['q', 'page', 'agent', 'flow', 'flow_id', 'model'])
      params.delete(key);
    params.set('group', 'flow');
    return consoleHref(`/console/spend?${params}`);
  }

  private renderGroupRow(group: SpendGroup) {
    const id = group.key ?? '';
    const open = this.openKey === id;
    const covered = group.state === 'Covered';
    const amount = covered
      ? 'Covered by subscription'
      : group.amount === null
        ? 'Unpriced'
        : formatUsd(group.amount);
    const share = group.share === null ? '—' : formatShare(group.share);
    const trend = group.trend === null ? '—' : formatTrend(group.trend);
    return html`<tr class="group ${open ? 'open' : ''}">
        <td class="name">
          <button
            aria-expanded=${open ? 'true' : 'false'}
            @click=${() => this.toggleGroup(group)}
          >
            ${group.label}
          </button>
          ${
            group.note
              ? html`<small
                  >${group.note}
                  ${
                    this.selection.dimension === 'agent' &&
                    group.key === 'flow_runs'
                      ? html`<a href=${this.byFlowHref()}>See spend by flow</a>`
                      : nothing
                  }</small
                >`
              : nothing
          }
          <span class="narrow-line"
            ><strong
              >${amount}${covered || group.amount === null ? '' : ' est.'}</strong
            >
            Share ${share}
            <span class="narrow-trend" title=${group.trend_note ?? ''}
              >${trend}</span
            ></span
          >
        </td>
        <td class="num amount col-amount">${amount}</td>
        ${this.personFees ? html`<td class="num">${formatUsd(this.personFees.by_user.find((u) => u.user_id === group.key)?.amount ?? 0)}</td>` : nothing}
        <td class="num col-share">${share}</td>
        <td class="num col-trend" title=${group.trend_note ?? ''}>${trend}</td>
        <td
          class="col-state"
          title=${group.state === 'Partial' ? (group.note ?? '') : ''}
        >
          ${usageChip(group.state, stateVariant(group.state))}
        </td>
      </tr>
      ${disclose(
        open,
        () =>
          html`<tr class="work">
            <td colspan=${this.personFees ? 6 : 5}>
              ${this.renderWork(group)}
            </td>
          </tr>`
      )}`;
  }

  private renderWork(group: SpendGroup) {
    const region = this.work;
    if (region.status === 'error' && !region.value)
      return this.renderError(region, () => this.loadWork(group.key, 0));
    if (!region.value)
      return html`<span class="skeleton" style="width: 50%"></span>`;
    const work = region.value;
    if (!work.units.length)
      return html`<p class="muted">No runs or sessions in this period.</p>`;
    return html`<ul aria-label="Work behind ${group.label}">
        ${work.units.map(
          (unit) =>
            html`<li>
              ${
                unit.href
                  ? html`<a href=${consoleHref(unit.href)}>${unit.label}</a>`
                  : html`<span>${unit.label}</span>`
              }
              <span class="muted"
                >${unit.requests.toLocaleString()}
                ${unit.requests === 1 ? 'request' : 'requests'}${
                  unit.retries
                    ? ` · ${unit.retries} ${unit.retries === 1 ? 'retry' : 'retries'}`
                    : ''
                }${unit.unpriced ? ` · ${unit.unpriced} without a price` : ''}</span
              >
              <span class="spacer"></span>
              <span class="num"
                >${unit.amount === null ? 'Unknown' : formatUsd(unit.amount)}</span
              >
              ${
                unit.pull_request &&
                unit.pull_request_url &&
                /^https?:\/\//i.test(unit.pull_request_url)
                  ? html`<a
                      href=${unit.pull_request_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      >${unit.pull_request}</a
                    >`
                  : nothing
              }
              ${
                unit.cost_href
                  ? html`<a href=${consoleHref(unit.cost_href)}>Cost</a>`
                  : nothing
              }
            </li>`
        )}
      </ul>
      ${
        work.units.length < work.total
          ? html`<sl-button
              size="small"
              @click=${() => this.loadWork(group.key, work.units.length)}
              >Show more
              (${(work.total - work.units.length).toLocaleString()})</sl-button
            >`
          : nothing
      }
      <p class="meta">
        Pull requests across these runs:
        <a href=${consoleHref('/console/spend?group=pull_request')}
          >Group by pull request</a
        >
      </p>`;
  }

  private renderReview() {
    const value = this.attention.value;
    return html`<sl-dialog
      label="Review"
      ?open=${this.reviewOpen}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.reviewOpen = false;
      }}
    >
      ${
        value?.budgets.length
          ? html`<h3>Budgets</h3>
              <ul class="review-list">
                ${value.budgets.map(
                  (b) =>
                    html`<li>
                      <span
                        >${b.label} · ${formatUsd(b.spent_usd)}
                        spent${
                          b.level === 'limit'
                            ? ` of ${formatUsd(b.limit_usd ?? 0)}`
                            : `, warning at ${formatUsd(b.threshold_usd ?? 0)}`
                        }</span
                      >
                      <a href=${consoleHref(b.href)}>Open budget</a>
                    </li>`
                )}
              </ul>`
          : nothing
      }
      ${!value?.budgets.length ? html`<p>Nothing needs attention.</p>` : nothing}
      <sl-button slot="footer" @click=${() => (this.reviewOpen = false)}
        >Close</sl-button
      >
    </sl-dialog>`;
  }

  private renderReprice() {
    const preview = this.repricePreview;
    const result = this.repriceResult;
    const model = new URLSearchParams(location.search).get('reprice_model');
    const days = this.repriceDays();
    const canEdit = this.canManageBudgets;
    const data = result ?? preview;
    const empty =
      data &&
      (data.rows_examined === 0 || data.rows_examined === data.rows_skipped);
    return html`<sl-dialog
      label="Apply to past usage"
      ?open=${this.repriceOpen}
      @sl-request-close=${(e: Event) => {
        if (this.repriceBusy && this.repricePreview) e.preventDefault();
      }}
      @sl-after-hide=${(e: Event) => {
        if (e.target !== e.currentTarget) return;
        this.clearReview();
        this.repriceOpen = false;
        replaceListFilters({ reprice: null, reprice_model: null });
      }}
    >
      <p>
        Past estimates can be recalculated without changing budget counters.
      </p>
      ${
        !canEdit
          ? html`<p role="note">
              The rate is saved. An admin with budget access can apply it to
              past usage.
            </p>`
          : nothing
      }
      <p>
        <strong>${data?.account_label ?? 'This account'} · All models</strong>
      </p>
      <p class="meta">
        ${model ? html`Rate under review · ${model} · ${new URLSearchParams(location.search).get('reprice')} UTC<br />` : nothing}
        ${
          this.repriceOnly
            ? nothing
            : html`Spend selection · ${this.selection.dimension}
              ${this.selection.dates ? datesLabel(this.selection.dates) : (this.selection.month ?? this.selection.range ?? 'budget period')}
              ${this.selection.search}`
        }
      </p>
      <div class="fields">
        <label
          >From · UTC
          <input
            type="date"
            .value=${this.repriceFrom}
            ?disabled=${!canEdit || Boolean(result) || Boolean(this.repriceBusy && preview)}
            @change=${(e: Event) => {
              this.repriceFrom = (e.target as HTMLInputElement).value;
              this.clearReview();
            }}
        /></label>
        <label
          >Until · UTC
          <input
            type="date"
            .value=${this.repriceUntil}
            ?disabled=${!canEdit || Boolean(result) || Boolean(this.repriceBusy && preview)}
            @change=${(e: Event) => {
              this.repriceUntil = (e.target as HTMLInputElement).value;
              this.clearReview();
            }}
        /></label>
        <label
          style="grid-auto-flow: column; justify-content: start; align-items: center"
          ><input
            type="checkbox"
            .checked=${this.repriceOnlyUnpriced}
            ?disabled=${!canEdit || Boolean(result) || Boolean(this.repriceBusy && preview)}
            @change=${(e: Event) => {
              this.repriceOnlyUnpriced = (e.target as HTMLInputElement).checked;
              this.clearReview();
            }}
          />
          Only unpriced requests</label
        >
      </div>
      ${
        days > REPRICE_MAX_DAYS
          ? html`<p class="meta">
              ${days} days selected. Apply at most ${REPRICE_MAX_DAYS} days at a
              time.
            </p>`
          : nothing
      }
      ${data ? repriceFacts(data, this.repriceFrom, this.repriceUntil) : this.repriceBusy ? html`<p role="status">Reviewing estimates…</p>` : nothing}
      <p class="consequence">
        This changes estimates across the account for these dates. Actual
        charges and budget counters stay as they are.
      </p>
      <p class="meta">
        Provider, imported, reconciled and subscription rows are excluded.
      </p>
      ${
        result
          ? html`<p role="status">
              Applied. ${result.rows_updated?.toLocaleString() ?? 0}
              ${result.rows_updated === 1 ? 'estimate' : 'estimates'} updated.
            </p>`
          : nothing
      }
      ${
        this.repriceError
          ? html`<p role="alert">${this.repriceError}</p>`
          : nothing
      }
      <sl-button
        slot="footer"
        ?disabled=${!!(this.repriceBusy && preview)}
        @click=${() => (this.repriceOpen = false)}
        >${result ? 'Close' : 'Cancel'}</sl-button
      >
      ${
        canEdit && !result && !empty
          ? preview
            ? html`<sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.repriceBusy}
                @click=${() => void this.applyReprice()}
                >Apply to past usage</sl-button
              >`
            : html`<sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.repriceBusy}
                @click=${() => void this.previewReprice()}
                >Review</sl-button
              >`
          : nothing
      }
    </sl-dialog>`;
  }

  render() {
    if (this.repriceOnly)
      return !this.denied && this.repriceMounted
        ? this.renderReprice()
        : nothing;
    if (this.denied)
      return html`<div class="error" role="alert">
        <span>An admin can grant the required access.</span>
        <sl-button size="small" href="/console">Go back</sl-button>
      </div>`;
    return html`${this.renderStrip()}${this.selection.notice ? html`<p role="status" data-testid="link-notice">${this.selection.notice}</p>` : nothing}${this.renderChart()}${this.renderMissingPrices()}${this.renderTools()}${this.renderGroups()}${this.renderSeatCharges()}${this.reviewMounted ? this.renderReview() : nothing}${this.repriceMounted ? this.renderReprice() : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'spend-console': SpendConsole;
  }
}
