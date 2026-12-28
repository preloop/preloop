import '../../components/page-filters';
import { pageFrameStyles } from '../../styles/page-frame';
import { pinControl } from '../../components/pin-view';
/**
 * Gateway traffic shows each reportable model request in a window, its
 * result, model, time, key, rate source and cost, with the coverage of the
 * window beside it. A missing rate carries Fix price on its row; a request
 * opens its run or session.
 *
 * The page and its count are separate reads, so the first page paints before
 * the account-wide count on a busy account. Today's cards stay below in the
 * host view.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { consoleHref } from '../../console-route-aliases';
import '../../components/price-gap-fix';
import { currentConsoleSession } from '../../console-session';
import { type DigestPeriod, parseDigestLink } from '../../utils/digest-period';
import { replaceListFilters } from '../../utils/list-filter-url';
import {
  normalizeTimeRangeKey,
  resolveTimeRange,
} from '../../utils/time-range';
import { investigationClock } from './cost-investigation';
import {
  type TrafficCoverage,
  type TrafficPage,
  type TrafficRequest,
  type TrafficResult,
  readSpend,
  bindSpendScope,
  formatUsd,
  countGatewayRequests,
  getTrafficCoverage,
  listGatewayRequests,
} from '../../spend-api';
import { PAGE_SIZE, rangeLabel, usageChip } from './spend-console';

const RANGES = [
  { value: '24h', label: '24 hours', hours: 24 },
  { value: '7d', label: '7 days', hours: 24 * 7 },
  { value: '30d', label: '30 days', hours: 24 * 30 },
  { value: '90d', label: '90 days', hours: 24 * 90 },
  { value: '1y', label: '1 year', hours: 24 * 365 },
] as const;
type TrafficRange = (typeof RANGES)[number]['value'];
/** Spend and Breakdowns write the same windows with their own keys. */
const RANGE_KEYS: Record<string, TrafficRange> = {
  'last-24h': '24h',
  'last-7': '7d',
  'last-30': '30d',
  'last-90': '90d',
  'last-365': '1y',
};

const RESULTS: readonly { value: TrafficResult | ''; label: string }[] = [
  { value: '', label: 'Any state' },
  { value: 'allowed', label: 'Allowed' },
  { value: 'failed', label: 'Failed' },
  { value: 'rate_limited', label: 'Rate limited' },
  { value: 'unpriced', label: 'Unpriced' },
];

/** Columns of the usage export, as the server writes them (no content). */
export const EXPORT_COLUMNS = [
  'Usage row ID',
  'Time',
  'Model alias',
  'Provider',
  'Upstream provider',
  'Upstream request ID',
  'Status',
  'Input tokens',
  'Output tokens',
  'Total tokens',
  'Estimated cost',
  'Upstream parameters',
  'Gateway request ID',
  'Private review',
  'Credential reference',
  'Transport attempts',
];

/** Both export controls download the same account CSV. */
export const usageCsvColumns = html`<p>
  <strong>CSV columns</strong> · ${EXPORT_COLUMNS.join(', ')}. Older exports may
  omit the last four columns.
</p>`;

export const usageCsvLookup = html`
  <p>
    Match the <code>X-Preloop-Gateway-Request-Id</code> response header to
    <code>gateway_request_id</code> in the CSV. The usage row has its own
    <code>id</code>. The provider’s ID is <code>upstream_request_id</code>.
  </p>
  <p>
    HTTP 403 with <code>private_review=True</code> and
    <code>transport_attempts=0</code> means the gateway refused the request
    before dispatch. Blank values are unknown.
  </p>
  <p>
    In <code>upstream_parameters</code>, the JSON boolean <code>store</code>
    records whether storage was requested. A missing flag is unknown. Neither
    value confirms provider receipt or retention.
  </p>
`;

export interface TrafficFilters {
  range: TrafficRange;
  query: string;
  result: TrafficResult | '';
  model: string;
  provider: string;
  key: string;
  agent: string;
  flow: string;
  /** Exact dates from a link; they replace the range until one is chosen. */
  period: DigestPeriod | null;
  /** When the linked page read its window, so both cover the same time. */
  asOf: string;
  offset: number;
}

/** A calendar range of a linked page ("This month") as exact dates. */
function calendarPeriod(range: string | null): DigestPeriod | null {
  const key = normalizeTimeRangeKey(range);
  if (!key || RANGE_KEYS[key]) return null;
  const { startDate, endDate } = resolveTimeRange(key, investigationClock());
  return startDate && endDate ? { startDate, endDate } : null;
}

/** Read filters from the URL; the range starts at 24 hours. */
export function readTrafficFilters(search: string): TrafficFilters {
  const params = new URLSearchParams(search);
  const key = normalizeTimeRangeKey(params.get('range'));
  // All time has no start here; the longest range is the closest to it.
  const range = key === 'all' ? '1y' : RANGE_KEYS[key ?? ''];
  const result = params.get('result');
  const page = Number(params.get('page') ?? '1');
  return {
    range: range ?? '24h',
    query: params.get('q') ?? '',
    result: RESULTS.some((r) => r.value === result && result)
      ? (result as TrafficResult)
      : '',
    model: params.get('model') ?? '',
    provider: params.get('provider') ?? '',
    key: params.get('key') ?? '',
    agent: params.get('agent') ?? '',
    flow: params.get('flow') ?? params.get('flow_id') ?? '',
    period:
      parseDigestLink(search).period ?? calendarPeriod(params.get('range')),
    asOf: params.get('as_of') ?? '',
    offset: Number.isSafeInteger(page) && page > 1 ? (page - 1) * PAGE_SIZE : 0,
  };
}

/** The result chip: a rate limit is not a failure and has no billed cost. */
export function resultChip(row: TrafficRequest): {
  label: string;
  variant: string;
} {
  if (row.status_code === 429)
    return { label: 'Rate limited', variant: 'neutral' };
  if (row.status_code >= 400) return { label: 'Failed', variant: 'danger' };
  if (row.unpriced) return { label: 'Unpriced', variant: 'warning' };
  return { label: 'Allowed', variant: 'success' };
}

/** Name the request by its work: flow run, agent or person, else its id. */
export function requestName(row: TrafficRequest): {
  label: string;
  href: string | null;
} {
  if (row.flow_execution_id)
    return {
      label: row.flow_name ?? 'Flow run',
      href: `/console/runs/${row.flow_execution_id}`,
    };
  const label =
    row.runtime_principal_name ?? `Request ${row.api_usage_id.slice(0, 8)}`;
  return {
    label,
    href: row.runtime_session_id
      ? `/console/sessions/${row.runtime_session_id}`
      : null,
  };
}

const RATE_SOURCES: Record<string, string> = {
  override: 'Account rate',
  model_config: 'Model rate',
  catalog: 'Catalogue',
  provider: 'Provider charge',
  reconciled: 'Reconciled',
  imported: 'Imported',
  subscription: 'Subscription',
  telemetry_estimate: 'Client estimate',
  unpriced: 'No rate',
};

function relative(iso: string): string {
  const then = Date.parse(
    iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z'
  );
  const minutes = Math.round((Date.now() - then) / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? 'yesterday' : `${days}d ago`;
}

@customElement('gateway-console')
export class GatewayConsole extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    consoleDialogStyles,
    css`
      :host {
        display: block;
      }
      .layout {
        display: grid;
        grid-template-columns: minmax(0, 1fr) 24rem;
        gap: var(--sl-spacing-large);
        align-items: start;
      }
      .tools {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }
      select,
      input[type='search'] {
        min-height: 2.25rem;
        padding: 0 var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
        border: 1px solid var(--sl-input-border-color);
        background: var(--sl-input-background-color);
        color: var(--sl-input-color);
        font: inherit;
        font-size: var(--console-text-body);
      }
      input[type='search'] {
        width: 12rem;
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
      .card {
        background: var(--console-surface, var(--sl-panel-background-color));
        border: 1px solid var(--console-card-border, transparent);
        border-radius: var(--sl-border-radius-large);
      }
      .card h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
        padding: var(--sl-spacing-medium) var(--sl-spacing-medium) 0;
      }
      .scope {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        align-items: center;
        margin-bottom: var(--sl-spacing-small);
        font-size: var(--console-text-meta);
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
      .muted,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      sl-dialog details {
        overflow-wrap: anywhere;
      }
      sl-dialog summary {
        cursor: pointer;
        color: var(--console-link-color);
      }
      a {
        color: var(--sl-color-primary-600);
      }
      td.request {
        overflow-wrap: anywhere;
        min-width: 9rem;
      }
      /* Share table space between long request names and model aliases. */
      @media (width > 767px) {
        td.request {
          max-width: 14rem;
        }
      }
      .card.table {
        overflow-x: auto;
      }
      td.col-time,
      td.col-rate {
        white-space: nowrap;
      }
      td.col-model button {
        padding: 0;
        border: 0;
        background: none;
        color: inherit;
        font: inherit;
        text-align: left;
        cursor: pointer;
        max-width: 14rem;
        overflow-wrap: anywhere;
        vertical-align: bottom;
      }
      /* Keep the list compact until the full alias is read. */
      td.col-model button:not(:focus):not(:hover) span {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 2;
        overflow: hidden;
      }
      .skeleton {
        display: block;
        height: 0.875rem;
        border-radius: 4px;
        background: var(--sl-color-neutral-200);
      }
      .side {
        padding: var(--sl-spacing-medium);
      }
      .side h2 {
        padding: 0 0 var(--sl-spacing-small);
      }
      .side p {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .side dl {
        display: grid;
        grid-template-columns: 1fr auto;
        margin: 0 0 var(--sl-spacing-medium);
        font-size: var(--console-text-body);
      }
      .side dt,
      .side dd {
        margin: 0;
        padding: var(--sl-spacing-2x-small) 0;
      }
      .side dd {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .side ul {
        list-style: none;
        margin: 0;
        padding: 0;
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      .side li::before {
        content: '›';
        margin-right: var(--sl-spacing-small);
        color: var(--sl-color-primary-600);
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
      .narrow-line,
      .narrow-model {
        display: none;
      }
      .rate-details {
        display: none;
      }
      .rate-details summary {
        display: flex;
        align-items: center;
        min-height: 44px;
        cursor: pointer;
        color: var(--sl-color-primary-600);
      }
      .rate-details summary::before {
        content: '+ ';
        margin-inline-end: var(--sl-spacing-x-small);
      }
      .rate-details[open] summary::before {
        content: '− ';
      }
      @media (max-width: 1599px) {
        .rate-details {
          display: block;
          overflow-wrap: anywhere;
          white-space: normal;
        }
        .col-key,
        .col-rate {
          display: none;
        }
        th,
        td {
          padding-inline: var(--sl-spacing-small);
        }
      }
      @media (max-width: 1279px) {
        .layout {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      @media (max-width: 1023px) {
        .col-time,
        .col-cost {
          display: none;
        }
        .narrow-line {
          display: block;
          grid-column: 1 / -1;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          padding-top: var(--sl-spacing-2x-small);
        }
      }
      @media (767px < width <= 1023px) {
        .narrow-line {
          padding-bottom: var(--sl-spacing-2x-small);
        }
      }
      @media (max-width: 767px) {
        /* A read row is four lines high here. */
        tr.waiting {
          height: 106px;
        }
        .pager {
          flex-basis: 100%;
          justify-content: space-between;
        }
        select,
        input[type='search'],
        .icon-button {
          min-height: var(--hit, 2.75rem);
        }
        .icon-button {
          width: var(--hit, 2.75rem);
        }
        thead {
          display: none;
        }
        tbody tr {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto;
          padding: var(--sl-spacing-small) 0;
          border-bottom: 1px solid var(--sl-color-neutral-200);
        }
        tbody td {
          border: none;
          height: auto;
          padding: 0 var(--sl-spacing-small);
        }
        .col-model {
          display: none;
        }
        .narrow-model {
          display: inline;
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

  @state() private filters = readTrafficFilters(location.search);
  @state() private page: TrafficPage | null = null;
  @state() private pageError: 'denied' | 'failed' | null = null;
  @state() private loadingPage = true;
  @state() private count: number | null = null;
  @state() private coverage: TrafficCoverage | null = null;
  @state() private coverageError = false;
  @state() private exportOpen = false;
  @state() private exportBusy = false;
  @state() private exportError = '';
  @state() private exportDone = '';

  private reads = new AbortController();
  private searchTimer?: number;
  private window = this.computeWindow();

  private releaseScope?: () => void;
  private pageGeneration = 0;

  connectedCallback(): void {
    super.connectedCallback();
    this.releaseScope = bindSpendScope(
      () => this.loadAll(),
      () => this.clearScope()
    );
  }

  disconnectedCallback(): void {
    this.releaseScope?.();
    this.clearScope();
    super.disconnectedCallback();
  }

  private clearScope(): void {
    this.reads.abort();
    window.clearTimeout(this.searchTimer);
    this.page = null;
    this.count = null;
    this.setCoverage(null);
    this.loadingPage = false;
    this.pageError = 'denied';
    this.exportOpen = false;
    this.exportBusy = false;
    this.exportDone = this.exportError = '';
  }

  private computeWindow(): { start: string; end: string } {
    const period = this.filters?.period;
    if (period) return { start: period.startDate, end: period.endDate };
    const hours =
      RANGES.find((r) => r.value === this.filters?.range)?.hours ?? 24;
    const end = this.filters?.asOf ? investigationClock() : new Date();
    // Round to the minute so cached reads of the same selection share a key.
    end.setUTCSeconds(0, 0);
    const start = new Date(end.getTime() - hours * 3_600_000);
    return { start: start.toISOString(), end: end.toISOString() };
  }

  /** The header headline, read by the host. */
  get headline(): string {
    return this.coverage?.headline ?? '';
  }

  private loadAll(): void {
    this.reads.abort();
    this.reads = new AbortController();
    this.exportBusy = false;
    this.window = this.computeWindow();
    this.loadCoverage();
    this.loadPage();
  }

  private query() {
    return {
      ...this.window,
      query: this.filters.query || undefined,
      result: this.filters.result || undefined,
      modelAlias: this.filters.model || undefined,
      providerName: this.filters.provider || undefined,
      apiKeyId: this.filters.key || undefined,
      agentId: this.filters.agent || undefined,
      flowId: this.filters.flow || undefined,
      offset: this.filters.offset,
      limit: PAGE_SIZE,
    };
  }

  /** Name the window in cache keys: a linked one is not the rolling range. */
  private windowKey(): string {
    return this.filters.period || this.filters.asOf
      ? this.window.start + '/' + this.window.end
      : this.filters.range;
  }

  private loadCoverage(): void {
    const signal = this.reads.signal;
    this.coverageError = false;
    const { hit, refresh } = readSpend(
      signal,
      'traffic.coverage',
      { range: this.windowKey() },
      (s) => getTrafficCoverage(this.window, s)
    );
    if (hit || this.coverage) this.setCoverage(hit ?? null);
    refresh.then(
      (value) => {
        if (!signal.aborted) this.setCoverage(value);
      },
      () => {
        if (!signal.aborted) this.coverageError = true;
      }
    );
  }

  private setCoverage(value: TrafficCoverage | null): void {
    this.coverage = value;
    this.dispatchEvent(
      new CustomEvent('traffic-headline', {
        detail: value?.headline ?? '',
        bubbles: true,
        composed: true,
      })
    );
  }

  private loadPage(): void {
    const signal = this.reads.signal;
    const generation = ++this.pageGeneration;
    const current = () => !signal.aborted && this.pageGeneration === generation;
    const query = this.query();
    const filters = {
      range: this.windowKey(),
      q: this.filters.query,
      result: this.filters.result,
      model: this.filters.model,
      provider: this.filters.provider,
      key: this.filters.key,
      agent: this.filters.agent,
      flow: this.filters.flow,
    };
    this.loadingPage = true;
    this.pageError = null;
    const { hit, refresh } = readSpend(
      signal,
      'traffic.page',
      { ...filters, offset: this.filters.offset },
      (s) => listGatewayRequests(query, s)
    );
    this.page = hit ?? null;
    refresh.then(
      (value) => {
        if (!current()) return;
        this.page = value;
        this.loadingPage = false;
      },
      () => {
        if (!current()) return;
        this.loadingPage = false;
        this.pageError = 'failed';
      }
    );
    this.count = null;
    const counted = readSpend(signal, 'traffic.count', filters, (s) =>
      countGatewayRequests(query, s)
    );
    if (counted.hit !== undefined) this.count = counted.hit;
    counted.refresh.then(
      (value) => {
        if (current()) this.count = value;
      },
      () => undefined
    );
  }

  private setFilters(patch: Partial<TrafficFilters>): void {
    const next = { ...this.filters, ...patch };
    if (!('offset' in patch)) next.offset = 0;
    this.filters = next;
    replaceListFilters({
      range: next.period || next.range === '24h' ? null : next.range,
      start_date: next.period?.startDate ?? null,
      end_date: next.period?.endDate ?? null,
      as_of: next.period ? null : next.asOf || null,
      q: next.query || null,
      result: next.result || null,
      model: next.model || null,
      provider: next.provider || null,
      key: next.key || null,
      agent: next.agent || null,
      flow: next.flow || null,
      flow_id: null,
      page: next.offset ? String(next.offset / PAGE_SIZE + 1) : null,
    });
  }

  private step(direction: number): void {
    this.setFilters({
      offset: Math.max(0, this.filters.offset + direction * PAGE_SIZE),
    });
    this.loadPage();
  }

  /** Open the export review for the current selection. */
  openExport(): void {
    if (this.reads.signal.aborted || !currentConsoleSession()) return;
    this.exportError = '';
    this.exportDone = '';
    this.exportOpen = true;
  }

  private async runExport(): Promise<void> {
    const { signal } = this.reads;
    const cache = currentConsoleSession()?.cache;
    if (signal.aborted || !cache) return;
    this.exportBusy = true;
    this.exportError = '';
    try {
      const query = new URLSearchParams({
        start_date: this.window.start,
        end_date: this.window.end,
      });
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/account/gateway-usage/export?${query}`,
        { signal, cache: 'no-store' }
      );
      if (signal.aborted) return;
      if ([401, 403, 409].includes(response.status)) return cache.dispose();
      if (response.status === 413) {
        this.exportError = 'Reduce the date range.';
        return;
      }
      if (!response.ok) {
        this.exportError = 'Could not verify yet. Check again.';
        return;
      }
      const blob = await response.blob();
      if (signal.aborted) return;
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'preloop-gateway-usage.csv';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      const rows = Math.max(
        0,
        (await blob.text()).split('\n').filter(Boolean).length - 1
      );
      if (signal.aborted) return;
      // The export and coverage use account totals. The list count only
      // describes requests that can be shown individually.
      const total = this.coverage?.requests;
      this.exportDone =
        total !== undefined && !this.filtersNarrow() && rows !== total
          ? `Downloaded ${rows.toLocaleString()} rows. The account has ${total.toLocaleString()} requests in this period.`
          : `Downloaded ${rows.toLocaleString()} rows.`;
    } catch {
      if (!signal.aborted)
        this.exportError = 'Could not verify yet. Check again.';
    } finally {
      if (!signal.aborted) this.exportBusy = false;
    }
  }

  private filtersNarrow(): boolean {
    const f = this.filters;
    return Boolean(
      f.query || f.result || f.model || f.provider || f.key || f.agent || f.flow
    );
  }

  private renderTools() {
    const shown = this.page?.items.length ?? 0;
    return html`<div class="tools page-bar">
      <input
        type="search"
        aria-label="Search gateway traffic"
        placeholder="Usage row ID or name"
        .value=${this.filters.query}
        @input=${(event: Event) => {
          const value = (event.target as HTMLInputElement).value;
          window.clearTimeout(this.searchTimer);
          this.searchTimer = window.setTimeout(() => {
            this.setFilters({ query: value.trim() });
            this.loadPage();
          }, 250);
        }}
      />
      <page-filters .active=${this.filters.result === RESULTS[0].value ? 0 : 1}>
        <select
          aria-label="State"
          .value=${this.filters.result}
          @change=${(event: Event) => {
            this.setFilters({
              result: (event.target as HTMLSelectElement)
                .value as TrafficResult,
            });
            this.loadPage();
          }}
        >
          ${RESULTS.map(
            (r) =>
              html`<option
                value=${r.value}
                ?selected=${r.value === this.filters.result}
              >
                ${r.label}
              </option>`
          )}
        </select>
        <select
          aria-label="Range"
          .value=${this.filters.period ? 'linked' : this.filters.range}
          @change=${(event: Event) => {
            this.setFilters({
              range: (event.target as HTMLSelectElement).value as TrafficRange,
              period: null,
              asOf: '',
            });
            this.loadAll();
          }}
        >
          ${
            this.filters.period
              ? html`<option value="linked" selected>
                  ${this.filters.period.startDate.slice(0, 10)} to
                  ${this.filters.period.endDate.slice(0, 10)}
                </option>`
              : nothing
          }
          ${RANGES.map(
            (r) =>
              html`<option
                value=${r.value}
                ?selected=${!this.filters.period && r.value === this.filters.range}
              >
                ${r.label}
              </option>`
          )}
        </select>
        ${pinControl('gateway', { range: this.filters.range, result: this.filters.result, restricted: !!(this.filters.key || this.filters.model || this.filters.provider || this.filters.agent || this.filters.flow || this.filters.period) })}
      </page-filters>
      <div class="pager" aria-live="polite">
        <span
          >${rangeLabel(this.filters.offset, shown, this.count, 'results')}</span
        >
        <button
          class="icon-button"
          aria-label="Previous page"
          ?disabled=${this.filters.offset === 0}
          @click=${() => this.step(-1)}
        >
          <sl-icon name="chevron-left" aria-hidden="true"></sl-icon>
        </button>
        <button
          class="icon-button"
          aria-label="Next page"
          ?disabled=${!this.page?.has_more}
          @click=${() => this.step(1)}
        >
          <sl-icon name="chevron-right" aria-hidden="true"></sl-icon>
        </button>
      </div>
    </div>`;
  }

  private renderScope() {
    const f = this.filters;
    const parts: [string, keyof TrafficFilters][] = [];
    if (f.model) parts.push(['Model ' + f.model, 'model']);
    if (f.provider) parts.push(['Provider ' + f.provider, 'provider']);
    if (f.key) parts.push(['Key ' + f.key.slice(0, 8), 'key']);
    // The rows name the agent or flow; the link carries only its id.
    if (f.agent)
      parts.push([
        f.agent === 'flow_runs'
          ? 'Flow runs'
          : 'Agent ' +
            (this.page?.items.find((row) => row.runtime_principal_name)
              ?.runtime_principal_name ?? f.agent.slice(0, 8)),
        'agent',
      ]);
    if (f.flow)
      parts.push([
        'Flow ' +
          (this.page?.items.find((row) => row.flow_id === f.flow)?.flow_name ??
            f.flow.slice(0, 8)),
        'flow',
      ]);
    if (!parts.length) return nothing;
    return html`<div class="scope">
      ${parts.map(
        ([label, key]) =>
          html`<sl-badge class="chip" variant="neutral">${label}</sl-badge>
            <sl-button
              size="small"
              variant="text"
              aria-label="Remove ${label}"
              @click=${() => {
                this.setFilters({ [key]: '' } as Partial<TrafficFilters>);
                this.loadPage();
              }}
              >Remove</sl-button
            >`
      )}
    </div>`;
  }

  private renderRow(row: TrafficRequest) {
    const name = requestName(row);
    const keyLabel =
      row.api_key_name ??
      (row.runtime_principal_type === 'user' ? 'Personal' : '—');
    const chip = resultChip(row);
    const back = location.pathname + location.search;
    // A request's own model id is not proof the person may open or price
    // that record; the server resolves the exact target or explains why.
    const alias = row.model_alias?.trim() ? row.model_alias : null;
    const fix =
      row.unpriced && alias
        ? html`<price-gap-fix .alias=${alias} .back=${back}></price-gap-fix>`
        : null;
    const cost =
      row.status_code === 429
        ? html`<span class="muted">No charge</span>`
        : fix
          ? fix
          : row.estimated_cost === null
            ? html`<span class="muted">—</span>`
            : html`${formatUsd(row.estimated_cost)}
                <span class="muted">est.</span>`;
    const model = alias ?? 'Unknown model';
    const source = row.unpriced
      ? 'No rate'
      : (RATE_SOURCES[row.rate_source ?? ''] ?? row.rate_source ?? '—');
    return html`<tr>
      <td class="request">
        ${
          name.href
            ? html`<a href=${consoleHref(name.href)}>${name.label}</a>`
            : name.label
        }
        <span class="narrow-line"
          ><span class="narrow-model">${model} · </span>${fix ?? cost}<span>
            · ${relative(row.timestamp)}</span
          ></span
        >
        <details class="rate-details">
          <summary>Key and rate</summary>
          <div>Key · ${keyLabel}</div>
          <div>Rate · ${source}</div>
        </details>
      </td>
      <td>${usageChip(chip.label, chip.variant)}</td>
      <td class="col-model">
        ${
          alias
            ? html`<button
                class="link"
                title="Only this model"
                @click=${() => {
                  this.setFilters({ model: alias });
                  this.loadPage();
                }}
              >
                <span>${alias}</span>
              </button>`
            : model
        }
      </td>
      <td class="col-time muted" title=${row.timestamp}>
        ${relative(row.timestamp)}
      </td>
      <td class="col-key muted">${keyLabel}</td>
      <td class="col-rate muted">${source}</td>
      <td class="num col-cost" title=${'Rate: ' + source}>${cost}</td>
    </tr>`;
  }

  private renderTable() {
    if (this.pageError && !this.page)
      return html`<div class="card">${this.renderError()}</div>`;
    const items = this.page?.items;
    if (items && !items.length && !this.loadingPage) {
      if (this.filtersNarrow())
        return html`<div class="card empty">
          <p>No requests match these filters.</p>
        </div>`;
      return html`<div class="card empty">
        <p>Model requests and limits will appear here.</p>
        <sl-button href=${consoleHref('/console/ai-models')}
          >Open Models</sl-button
        >
      </div>`;
    }
    return html`<div
      class="card table"
      aria-busy=${this.loadingPage && !items ? 'true' : 'false'}
    >
      <table aria-label="Gateway requests">
        <thead>
          <tr>
            <th scope="col">Request</th>
            <th scope="col">Result</th>
            <th scope="col" class="col-model">Model</th>
            <th scope="col" class="col-time">Time</th>
            <th scope="col" class="col-key">Key</th>
            <th scope="col" class="col-rate">Rate</th>
            <th scope="col" class="num col-cost">Cost</th>
          </tr>
        </thead>
        <tbody>
          ${
            items
              ? repeat(
                  items,
                  (row) => row.api_usage_id,
                  (row) => this.renderRow(row)
                )
              : Array.from(
                  { length: 8 },
                  () =>
                    html`<tr class="waiting">
                      <td>
                        <span class="skeleton" style="width: 9rem"></span>
                      </td>
                      <td>
                        <span class="skeleton" style="width: 4rem"></span>
                      </td>
                      <td class="col-model"></td>
                      <td class="col-time"></td>
                      <td class="col-key"></td>
                      <td class="col-rate"></td>
                      <td class="col-cost"></td>
                    </tr>`
                )
          }
        </tbody>
      </table>
      ${this.pageError ? this.renderError() : nothing}
    </div>`;
  }

  private renderError() {
    if (this.pageError === 'denied')
      return html`<div class="error" role="alert">
        <span>An admin can grant the required access.</span>
        <sl-button size="small" href="/console">Go back</sl-button>
      </div>`;
    return html`<div class="error" role="alert">
      <span>Could not load Gateway traffic.</span>
      <sl-button size="small" @click=${() => this.loadPage()}>Retry</sl-button>
    </div>`;
  }

  private renderSide() {
    const c = this.coverage;
    const since = this.window.start.slice(0, 10);
    return html`<aside class="card side" aria-label="In this account">
      <h2>In this account</h2>
      ${
        this.coverageError && !c
          ? html`<div class="error" role="alert">
              <span>Could not load coverage.</span>
              <sl-button size="small" @click=${() => this.loadCoverage()}
                >Retry</sl-button
              >
            </div>`
          : c
            ? html`<dl>
                <dt>Requests</dt>
                <dd>${c.requests.toLocaleString()}</dd>
                <dt>Failed</dt>
                <dd>${(c.failed - c.rate_limited).toLocaleString()}</dd>
                <dt>Rate limited</dt>
                <dd>${c.rate_limited.toLocaleString()}</dd>
                <dt>No price</dt>
                <dd>${c.unpriced.toLocaleString()}</dd>
              </dl>`
            : html`<span
                class="skeleton"
                style="width: 60%; margin-bottom: 1rem"
              ></span>`
      }
      ${
        c?.price_gaps.length
          ? html`<p>Check missing prices before relying on a dollar limit.</p>`
          : nothing
      }
      <ul>
        ${(c?.price_gaps ?? []).slice(0, 3).map(
          (gap) =>
            html`<li>
              <price-gap-fix
                named
                .alias=${gap.model_alias}
                .back=${location.pathname + location.search}
              ></price-gap-fix>
            </li>`
        )}
        ${
          c?.unpriced
            ? html`<li>
                <a href=${consoleHref(`/console/spend?reprice=${since}`)}
                  >Apply to past usage</a
                >
              </li>`
            : nothing
        }
        <li><a href=${consoleHref('/console/spend')}>Spend</a></li>
      </ul>
    </aside>`;
  }

  private renderExport() {
    const start = this.window.start.slice(0, 16).replace('T', ' ');
    const end = this.window.end.slice(0, 16).replace('T', ' ');
    return html`<sl-dialog
      label="Export usage"
      ?open=${this.exportOpen}
      @sl-after-hide=${(e: Event) => {
        if (e.target === e.currentTarget) this.exportOpen = false;
      }}
    >
      <p>
        Download up to 10,000 account requests within your available history.
        Choose a shorter range for larger exports.
      </p>
      <p class="meta">
        ${start} to ${end} UTC. Message content and key material are never
        included.
      </p>
      ${
        this.filtersNarrow()
          ? html`<p class="meta">
              The file includes all available requests in this date range.
              Search, state, model, provider, key, agent and flow filters do not
              apply.
            </p>`
          : nothing
      }
      <div class="meta">
        ${usageCsvColumns}
        <details>
          <summary>Find a refused request in the CSV</summary>
          ${usageCsvLookup}
        </details>
      </div>
      ${this.exportDone ? html`<p role="status">${this.exportDone}</p>` : nothing}
      ${this.exportError ? html`<p role="alert">${this.exportError}</p>` : nothing}
      <sl-button slot="footer" @click=${() => (this.exportOpen = false)}
        >${this.exportDone ? 'Close' : 'Cancel'}</sl-button
      >
      ${
        this.exportDone
          ? nothing
          : html`<sl-button
              slot="footer"
              variant="primary"
              ?loading=${this.exportBusy}
              @click=${() => void this.runExport()}
              >Export usage</sl-button
            >`
      }
    </sl-dialog>`;
  }

  render() {
    if (this.pageError === 'denied') return this.renderError();
    return html`<div class="layout">
        <div>
          ${this.renderTools()}${this.renderScope()}${this.renderTable()}
        </div>
        ${this.renderSide()}
      </div>
      ${this.renderExport()}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'gateway-console': GatewayConsole;
  }
}
