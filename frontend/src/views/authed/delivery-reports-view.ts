import './velocity-report';
import {
  estimated,
  subtotal,
  readSummary,
  caveats,
  type CostSummary,
} from '../../pull-request-cost';
import { readPinOptions, pinControl } from '../../components/pin-view';
import {
  getDeliveryReportSubscription,
  saveDeliveryReportSubscription,
} from '../../delivery-report-policy-api';
import {
  DialogProblem,
  mountReports,
  reportStyles,
  day,
  selectField,
  warm,
} from './reports-page';
import { badge, recordRead } from './record-list';
import type { ConsoleSession } from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import {
  LitElement,
  html,
  css,
  unsafeCSS,
  nothing,
  type TemplateResult,
} from 'lit';
import { customElement, state } from 'lit/decorators.js';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  listDeliveryReports,
  type DeliveryReportFailingFlow,
  type DeliveryReportRow,
} from '../../delivery-reports-api';
import { PermissionError } from '../../permissions';
import { formatRelativeTime, parseUTCDate } from '../../utils/date';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  collectionFailed,
  failureLabel,
  periodLabel,
  runLabel,
} from '../../utils/delivery-report';
import { ReportAccess, DeliveryPage } from './delivery-report-access';
import { reportPriceReadable, visibleDeliveryReport } from './execution-cost';
import '../../components/view-header';
import '../../components/permission-denied';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

export const PAGE_SIZE = 25;
export const VIEW_MODE_KEY = 'preloop.delivery_reports.view_mode';

const RANGES: { value: string; label: string; days: number | null }[] = [
  { value: '30', label: 'Last 30 days', days: 30 },
  { value: '90', label: 'Last 90 days', days: 90 },
  { value: '365', label: 'Last year', days: 365 },
  { value: 'all', label: 'All time', days: null },
];

type ViewMode = 'list' | 'cards';

function storedViewMode(): ViewMode {
  try {
    return localStorage.getItem(VIEW_MODE_KEY) === 'cards' ? 'cards' : 'list';
  } catch {
    return 'list';
  }
}

/** Only format an actual measurement as money. */
export function spendLabel(value: number | null | undefined): string {
  return Number.isFinite(value) ? `${formatUsd(value)} est.` : '—';
}

/** Use the same price and explanation in every view of a report. */
export function reportSpend(row: DeliveryReportRow): TemplateResult {
  if (row.cost_withheld)
    return html`<span title="Spend is restricted">Withheld</span>`;
  if (typeof row.cost_usd === 'number' && Number.isFinite(row.cost_usd))
    return html`<span title=${formatUsdExact(row.cost_usd)}
      >${spendLabel(row.cost_usd)}</span
    >`;
  return row.cost_withheld === false
    ? html`<span title="No price was recorded for this run">Unknown</span>`
    : html`<span title="Spend unavailable">Unavailable</span>`;
}

/**
 * `/console/delivery-reports`: one row per Delivery Report run, newest first.
 *
 * A filter bar, an honest count and a table (cards on a phone). Paging uses
 * the server's total; search and the project filter narrow the page in view
 * and the count says so.
 */
@customElement('delivery-reports-view')
export class DeliveryReportsView extends LitElement {
  private access?: ReportAccess;
  private reports?: DeliveryWeeks;
  static styles = [
    reportStyles,
    unsafeCSS(consoleStyles),
    css`
      /* A person has to act: one amber line per failing report flow,
         same recipe as the Overview attention strip. */
      .failing-strip {
        align-items: center;
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          var(--console-surface)
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 35%, transparent);
        border-radius: var(--sl-border-radius-medium);
        display: flex;
        gap: var(--sl-spacing-small);
        margin-bottom: 12px;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      }
      .failing-strip sl-icon {
        color: var(--sl-color-warning-600);
        flex-shrink: 0;
        font-size: 18px;
      }
      .failing-strip-text {
        color: var(--sl-color-warning-800);
        min-width: 0;
      }
      .filter-bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
        margin-bottom: 12px;
      }
      .filter-bar sl-input {
        flex: 1 1 240px;
        max-width: 280px;
      }
      .filter-bar sl-select {
        width: 160px;
      }
      /* Named for a screen reader; the filter bar has no room to print it. */
      .filter-bar sl-input::part(form-control-label),
      .filter-bar sl-select::part(form-control-label) {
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
      .count {
        margin-left: auto;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
      }
      table {
        width: 100%;
        border-collapse: collapse;
      }
      th,
      td {
        padding: 10px 16px;
        text-align: left;
        border-bottom: 1px solid var(--console-hairline);
        font-size: var(--console-text-body);
        vertical-align: top;
      }
      th {
        color: var(--console-meta-color);
        font-weight: 500;
      }
      .num {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .meta {
        color: var(--console-meta-color);
      }
      a {
        color: var(--sl-color-primary-700);
        text-decoration: none;
      }
      a:hover,
      a:focus-visible {
        text-decoration: underline;
      }
      .cards {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      .cards li {
        padding: 12px 16px;
        border-bottom: 1px solid var(--console-hairline);
      }
      .cards .facts {
        margin-top: 4px;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        font-variant-numeric: tabular-nums;
        text-wrap: balance;
      }
      .cards .spend {
        display: flex;
        gap: var(--sl-spacing-x-small);
        margin-top: var(--sl-spacing-2x-small);
        color: var(--console-body-color);
      }
      .empty {
        display: flex;
        align-items: center;
        justify-content: center;
        min-height: 72px;
        color: var(--console-meta-color);
      }
      .pager {
        display: flex;
        justify-content: flex-end;
        align-items: center;
        gap: 8px;
        margin-top: 12px;
        font-variant-numeric: tabular-nums;
      }
      .view-switch {
        display: inline-flex;
      }
      @media (max-width: 640px) {
        .view-switch {
          display: none;
        }
        .filter-bar sl-input,
        .filter-bar sl-select {
          max-width: none;
          width: 100%;
        }
      }
    `,
  ];

  @state() private rows: DeliveryReportRow[] = [];
  @state() private total = 0;
  @state() private failing: DeliveryReportFailingFlow[] = [];
  @state() private offset = 0;
  @state() private range = '30';
  @state() private search = '';
  @state() private project = '';
  @state() private loading = true;
  @state() private error: string | null = null;
  @state() private permissionError: PermissionError | null = null;
  @state() private viewMode: ViewMode = storedViewMode();
  @state() private narrow = false;

  private media: MediaQueryList | null = null;
  private readonly onMedia = () => {
    this.narrow = Boolean(this.media?.matches);
  };

  connectedCallback(): void {
    super.connectedCallback();
    mountReports(
      this,
      (session) => {
        this.reports = new DeliveryWeeks(this, session);
      },
      () => {
        if (typeof window.matchMedia === 'function') {
          this.media = window.matchMedia('(max-width: 640px)');
          this.narrow = this.media.matches;
          this.media.addEventListener?.('change', this.onMedia);
        }
        this.access = new ReportAccess(
          this,
          () => this.withhold(),
          (error) => {
            this.clearReport();
            this.permissionError = error;
          }
        );
        void this.load();
      }
    );
  }

  disconnectedCallback(): void {
    this.access?.disconnect();
    this.access = undefined;
    this.clearReport();
    this.reports?.disconnect();
    this.reports = undefined;
    this.media?.removeEventListener?.('change', this.onMedia);
    super.disconnectedCallback();
  }

  private since(): string | null {
    const days = RANGES.find((r) => r.value === this.range)?.days;
    if (!days) return null;
    return new Date(Date.now() - days * 86400000).toISOString();
  }

  private withhold(): void {
    this.rows = this.rows.map((row) => visibleDeliveryReport(row, false));
  }

  private clearReport(): void {
    this.rows = [];
    this.failing = [];
    this.total = this.offset = 0;
    this.project = this.search = '';
    this.range = '30';
    this.loading = false;
  }

  async load(): Promise<void> {
    if (!this.access?.active) return;
    this.loading = true;
    this.error = null;
    this.permissionError = null;
    await this.access.read(
      (signal) =>
        listDeliveryReports(
          {
            limit: PAGE_SIZE,
            offset: this.offset,
            since: this.since(),
          },
          signal
        ),
      (page, priced) => {
        this.rows = page.items.map((row) => visibleDeliveryReport(row, priced));
        this.total = page.total;
        this.failing = page.failing_flows ?? [];
        this.loading = false;
      },
      (error) => {
        this.loading = false;
        if (error instanceof PermissionError) {
          if (error.requiredPermission === 'view_cost' && this.rows.length) {
            this.withhold();
            return;
          }
          this.clearReport();
          this.permissionError = error;
        } else {
          this.error = 'Could not load delivery reports.';
        }
      }
    );
  }

  private visibleRows(): DeliveryReportRow[] {
    const needle = this.search.trim().toLowerCase();
    return this.rows.filter((row) => {
      if (this.project && !row.projects.includes(this.project)) return false;
      if (!needle) return true;
      const haystack = [
        runLabel(row.window, row.started_at),
        periodLabel(row.window),
        row.flow_name ?? '',
        ...row.projects,
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(needle);
    });
  }

  private setViewMode(mode: ViewMode): void {
    this.viewMode = mode;
    try {
      localStorage.setItem(VIEW_MODE_KEY, mode);
    } catch {
      /* storage unavailable: the choice lasts for this visit */
    }
  }

  private countLabel(visible: number): string {
    const noun = this.total === 1 ? 'report' : 'reports';
    const filtered = Boolean(this.search.trim() || this.project);
    if (!filtered) return `${this.total} ${noun}`;
    // Search and the project filter narrow the page in view, not the
    // whole range, so the count names both.
    return `${visible} of ${this.rows.length} on this page · ${this.total} ${noun}`;
  }

  private renderTime(value: string | null) {
    if (!value) return html`<span class="meta">—</span>`;
    return html`<span class="meta" title=${parseUTCDate(value).toLocaleString()}
      >${formatRelativeTime(value, new Date(), { maxRelativeDays: 3650 })}</span
    >`;
  }

  private renderTable(rows: DeliveryReportRow[]) {
    return html`<div class="table-card">
      <table data-testid="reports-table">
        <thead>
          <tr>
            <th scope="col" aria-sort="descending">Report</th>
            <th scope="col">Period</th>
            <th scope="col">Projects</th>
            <th scope="col" class="num">Shipped</th>
            <th
              scope="col"
              class="num"
              title="Closed issues that are partial or have an evidence gap"
            >
              Unverified closes
            </th>
            <th scope="col" class="num">Proposals</th>
            <th scope="col" class="num">Spend</th>
            <th scope="col">Ran</th>
          </tr>
        </thead>
        <tbody>
          ${rows.map(
            (row) =>
              html`<tr data-testid="report-row">
                <td>
                  <a href=${consoleHref(`/console/delivery-reports/${row.id}`)}
                    >${runLabel(row.window, row.started_at)}</a
                  >
                  ${this.renderStatus(row)}
                </td>
                <td>${periodLabel(row.window)}</td>
                <td>
                  ${row.projects.join(', ') || html`<span class="meta">—</span>`}
                </td>
                ${
                  collectionFailed(row)
                    ? html`<td colspan="4">${this.renderFailure(row)}</td>`
                    : html`<td class="num">${row.shipped}</td>
                        <td class="num">${row.closed_unverified}</td>
                        <td class="num">${row.proposals}</td>
                        <td class="num">${reportSpend(row)}</td>`
                }
                <td>${this.renderTime(row.started_at)}</td>
              </tr>`
          )}
        </tbody>
      </table>
    </div>`;
  }

  private renderFailure(row: DeliveryReportRow) {
    return html`<span class="failure"
      >Unavailable ·
      <a href=${consoleHref(`/console/delivery-reports/${row.id}`)}
        >View collection failure</a
      >
    </span>`;
  }

  private renderStatus(row: DeliveryReportRow) {
    const failed = collectionFailed(row);
    if (!failed && row.status === 'SUCCEEDED') return nothing;
    return html`<sl-badge pill variant=${failed ? 'danger' : 'neutral'}
      >${failureLabel(row)}</sl-badge
    >`;
  }

  private renderCards(rows: DeliveryReportRow[]) {
    return html`<ul class="cards table-card" data-testid="reports-cards">
      ${rows.map(
        (row) =>
          html`<li data-testid="report-row">
            <a href=${consoleHref(`/console/delivery-reports/${row.id}`)}
              >${runLabel(row.window, row.started_at)}</a
            >
            ${this.renderStatus(row)}
            <div class="facts">
              ${periodLabel(row.window)} ·
              ${
                collectionFailed(row)
                  ? this.renderFailure(row)
                  : html`${row.shipped} shipped ·
                      ${row.closed_unverified}&nbsp;unverified
                      ${row.closed_unverified === 1 ? 'close' : 'closes'} ·
                      ${row.proposals}&nbsp;${row.proposals === 1 ? 'proposal' : 'proposals'}
                      <span class="spend">Spend ${reportSpend(row)}</span>`
              }
            </div>
          </li>`
      )}
    </ul>`;
  }

  private renderBody() {
    if (this.loading && this.rows.length === 0) {
      return html`<div class="empty">Loading…</div>`;
    }
    if (this.error) {
      return html`<div class="empty" role="alert">${this.error}</div>`;
    }
    const priced = !this.loading && !!this.access?.can('view_cost');
    const rows = this.visibleRows().map((row) =>
      visibleDeliveryReport(row, priced)
    );
    if (rows.length === 0) {
      return html`<div class="empty">
        ${
          this.total === 0
            ? html`No delivery reports yet.&nbsp;<a href="/console/flows/new"
                  >Create a Delivery Report flow</a
                >`
            : 'No reports match these filters.'
        }
      </div>`;
    }
    const cards = this.narrow || this.viewMode === 'cards';
    return cards ? this.renderCards(rows) : this.renderTable(rows);
  }

  private renderPager() {
    if (this.total <= PAGE_SIZE) return nothing;
    const first = this.offset + 1;
    const last = Math.min(this.offset + PAGE_SIZE, this.total);
    return html`<div class="pager" data-testid="pager">
      <span class="meta">${first}–${last} of ${this.total}</span>
      <sl-button
        size="small"
        ?disabled=${this.offset === 0}
        @click=${() => {
          this.offset = Math.max(0, this.offset - PAGE_SIZE);
          void this.load();
        }}
        >Previous</sl-button
      >
      <sl-button
        size="small"
        ?disabled=${last >= this.total}
        @click=${() => {
          this.offset += PAGE_SIZE;
          void this.load();
        }}
        >Next</sl-button
      >
    </div>`;
  }

  /** Report flows whose last two or more scheduled runs failed. */
  private renderFailing() {
    if (this.failing.length === 0) return nothing;
    return this.failing.map(
      (flow) =>
        html`<div class="failing-strip" role="status">
          <sl-icon name="exclamation-triangle" aria-hidden="true"></sl-icon>
          <span class="failing-strip-text">
            <strong>${flow.flow_name || 'Delivery Report'}</strong> has not
            succeeded in its last ${flow.consecutive_failures} scheduled runs.
            ${flow.reason}
          </span>
          <a
            href=${consoleHref(`/console/delivery-reports/${flow.latest_execution_id}`)}
            >View the latest run</a
          >
        </div>`
    );
  }

  render() {
    if (this.reports)
      return this.reports.readable
        ? this.reports.render()
        : html`<p role="alert">An admin can grant the required access.</p>`;
    if (this.permissionError) {
      return html`<view-header
          headerText="Delivery reports"
          width="wide"
        ></view-header>
        <div class="column-layout wide">
          <permission-denied
            required-permission=${
              this.permissionError.requiredPermission || 'view_flows'
            }
            message=${this.permissionError.message}
          ></permission-denied>
        </div>`;
    }
    const projects = [...new Set(this.rows.flatMap((r) => r.projects))].sort();
    const visible = this.visibleRows();
    return html`
      <view-header
        headerText="Delivery reports"
        description="What landed in each period, what the available evidence supports against stated criteria, and which gaps deserve investigation."
        width="wide"
      ></view-header>
      <div class="column-layout wide">
        <div class="main-column">
          ${this.access?.notice} ${this.renderFailing()}
          <div class="filter-bar">
            <sl-input
              size="small"
              placeholder="Search reports"
              label="Search reports"
              clearable
              .value=${this.search}
              @sl-input=${(e: Event) => {
                this.search = (e.target as HTMLInputElement).value;
              }}
            >
              <sl-icon name="search" slot="prefix"></sl-icon>
            </sl-input>
            <sl-select
              size="small"
              label="Project"
              .value=${this.project || 'all'}
              @sl-change=${(e: Event) => {
                const value = (e.target as HTMLSelectElement).value;
                this.project = value === 'all' ? '' : value;
              }}
            >
              <sl-option value="all">All projects</sl-option>
              ${projects.map(
                (p) => html`<sl-option value=${p}>${p}</sl-option>`
              )}
            </sl-select>
            <sl-select
              size="small"
              label="Time range"
              .value=${this.range}
              @sl-change=${(e: Event) => {
                this.range = (e.target as HTMLSelectElement).value;
                this.offset = 0;
                void this.load();
              }}
            >
              ${RANGES.map(
                (r) => html`<sl-option value=${r.value}>${r.label}</sl-option>`
              )}
            </sl-select>
            <span class="count" aria-live="polite" data-testid="report-count"
              >${
                this.loading && this.rows.length === 0
                  ? ''
                  : this.countLabel(visible.length)
              }</span
            >
            <span class="view-switch" role="group" aria-label="View">
              <sl-button
                size="small"
                variant=${this.viewMode === 'list' ? 'primary' : 'default'}
                outline
                aria-pressed=${this.viewMode === 'list'}
                @click=${() => this.setViewMode('list')}
                ><sl-icon name="list-ul" label="List"></sl-icon
              ></sl-button>
              <sl-button
                size="small"
                variant=${this.viewMode === 'cards' ? 'primary' : 'default'}
                outline
                aria-pressed=${this.viewMode === 'cards'}
                @click=${() => this.setViewMode('cards')}
                ><sl-icon name="grid" label="Cards"></sl-icon
              ></sl-button>
            </span>
          </div>
          ${this.renderBody()} ${this.renderPager()}
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'delivery-reports-view': DeliveryReportsView;
  }
}

/** The repositories of a week. A flow's name is never one of them. */
function repositoryText(r: DeliveryReportRow): string {
  const targeted = r.targeted_repositories;
  if (r.projects.length) return r.projects.join(', ');
  return targeted
    ? `${targeted} ${targeted === 1 ? 'repository' : 'repositories'} targeted`
    : 'No repository data';
}

interface ScheduleStatus {
  self: string;
  email: boolean;
  projects: string[];
  members: { id: string; name: string }[];
  schedules: {
    project_id?: string;
    id: string;
    revision: number;
    project: string;
    recipients?: string[];
    weekday: number;
    at: string;
    zone: string;
    next_at: string;
    last_success?: string;
    email: boolean;
    velocity?: boolean;
  }[];
  receipts: {
    id: string;
    recipient: string;
    at: string;
    execution_id: string;
    status: string;
    email: string;
    schedule_id: string;
  }[];
  failing: DeliveryReportFailingFlow[];
  /** Other people have a schedule this reader is not part of. */
  others?: boolean;
  /** A report flow that runs on its own schedule. */
  flow?: { id: string; name: string } | null;
}
interface Preview {
  review: string;
  id?: string;
  revision?: number;
  next_at: string;
  replaces: boolean;
  recipients: {
    id: string;
    name: string;
    scope: string;
    cost?: boolean;
    samples?: {
      open: boolean;
      export: boolean;
      outside: boolean;
      custom?: boolean;
    };
  }[];
}

const DAYS = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
];
const SCHEDULES = '/delivery-reports/schedules';
function deliveryTime(when: string, zone: string): string {
  return new Date(when).toLocaleString('en-GB', {
    timeZone: zone,
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    timeZoneName: 'longOffset',
  });
}

/** The report week as Classic names it: "7 Dec to 14 Dec" (#3357). */
export function weekName(from: string | null, to: string | null): string {
  return to ? `${day(from)} to ${day(to)}` : 'Week of ' + day(from);
}

class DeliveryWeeks extends DeliveryPage<DeliveryReportRow, ScheduleStatus> {
  private tab =
    new URLSearchParams(location.search).get('tab') === 'velocity'
      ? 'Velocity'
      : 'Delivery';
  private tabs = ['Delivery', 'Velocity'];
  private switchTab = (name: string) => {
    this.tab = name;
    this.changed();
  };
  private range = 'all';
  private preference?: boolean;
  private undoUntil = 0;
  constructor(host: LitElement, session: ConsoleSession) {
    super(host, session, 'Delivery');
    if (!this.readable) return;
    const { state, days } = readPinOptions('reports');
    this.range = days || 'all';
    this.bind(
      '/delivery-reports',
      {
        ...(state && { state }),
        ...(days &&
          days !== 'all' && {
            since: new Date(Date.now() - Number(days) * 86400000).toISOString(),
          }),
      },
      VIEW_MODE_KEY
    );
    void this.read(SCHEDULES);
  }
  private live?: CostSummary;
  private liveRead?: AbortController;
  private liveKey = '';
  private liveFailed = false;
  private readonly now = new Date();

  override disconnect() {
    this.liveRead?.abort();
    this.live = undefined;
    super.disconnect();
  }

  private liveCard(week?: DeliveryReportRow) {
    // Hide the scoped result during a renewal. A verified same-reader
    // renewal can reuse it without starting another weekly read.
    if (!this.can('view_flows')) return nothing;
    if (
      !this.pageConfirmed ||
      !this.mayReadCost ||
      !this.data ||
      week?.cost_withheld
    ) {
      this.liveRead?.abort();
      this.live = undefined;
      this.liveKey = '';
      return nothing;
    }
    const lastMonday = new Date(this.now);
    lastMonday.setUTCDate(
      lastMonday.getUTCDate() - ((lastMonday.getUTCDay() + 6) % 7)
    );
    lastMonday.setUTCHours(0, 0, 0, 0);
    const end = week?.window.to || week?.started_at || lastMonday.toISOString();
    const start =
      week?.window.from ||
      new Date(Date.parse(end) - 7 * 86400000).toISOString();
    const params = new URLSearchParams({ basis: 'merged', start, end });
    for (const s of this.data.schedules)
      if (
        s.project_id &&
        (!week?.projects.length || week.projects.includes(s.project))
      )
        params.append('project_id', s.project_id);
    const key = params.toString();
    if (this.liveKey !== key) {
      this.liveRead?.abort();
      this.liveKey = key;
      this.liveFailed = false;
      this.live = undefined;
      const { signal } = (this.liveRead = new AbortController());
      readSummary(params, signal)
        .then((response) => {
          if (signal.aborted) return;
          if (!this.mayReadCost) {
            this.liveKey = '';
            return;
          }
          if (!response.per_pull_request) throw new Error();
          this.live = response;
          this.changed();
        })
        .catch(() => {
          if (!signal.aborted) {
            this.liveFailed = true;
            this.changed();
          }
        });
    }
    if (this.liveFailed)
      return html`<p>
        Could not load cost per pull request.
        <button
          @click=${() => {
            this.liveKey = '';
            this.changed();
          }}
        >
          Retry
        </button>
      </p>`;
    const a = this.live?.per_pull_request;
    // Without a report there is mostly no cost either: no line that leaves.
    if (!a)
      return week
        ? html`<p aria-busy="true">Loading cost per pull request…</p>`
        : nothing;
    if (!a.of) return nothing;
    return html`<section class="record-panel">
      <h2>
        ${a.mean == null ? subtotal(a, 'merged pull requests') : estimated(a.mean) + ' per merged pull request'}
      </h2>
      <p>
        Week of ${day(start)} · from ${a.counted} of ${a.of} merged. Read from
        Spend, so it does not wait for the report.
        <a href=${this.weekLink(week)}>Open in Spend</a>
      </p>
      ${caveats(this.live!)}
    </section>`;
  }
  private weekLink(row?: DeliveryReportRow) {
    const params = new URLSearchParams({ group: 'pull_request' });
    if (!row && this.liveKey)
      return '/console/spend?group=pull_request&' + this.liveKey;
    for (const s of this.data?.schedules ?? [])
      if (s.project_id && row?.projects.includes(s.project))
        params.append('project_id', s.project_id);
    if (row?.window.from && row.window.to) {
      params.set('start', row.window.from);
      params.set('end', row.window.to);
    }
    return '/console/spend?' + params;
  }
  private figure(row: DeliveryReportRow, first: boolean) {
    if (!reportPriceReadable(row)) return reportSpend(row);
    const stored = row.cost;
    const live = first ? this.live?.per_pull_request : undefined;
    if (stored || live) {
      const amount = stored ? stored.per_pull_request : live?.mean;
      const n = stored ?? live!;
      const note =
        (stored?.sessions ?? this.live?.sessions) === 'left_out'
          ? ' · Sessions not counted.'
          : '';
      return (
        (amount == null
          ? n.of + ' merged · ' + estimated(n.subtotal) + ' in all'
          : estimated(amount) + ' · ' + n.counted + ' of ' + n.of) + note
      );
    }
    return row.cost_per_pr != null
      ? estimated(row.cost_per_pr)
      : html`<a href=${this.weekLink(row)}>See in Spend</a>`;
  }
  private schedule = (): void => {
    const data = this.data;
    if (!data) return;
    const project =
      new URLSearchParams(location.search).get('project') ||
      data.schedules[0]?.project ||
      data.projects[0] ||
      '';
    const existing = data.schedules.find((s) => s.project === project);
    const draft = {
      project,
      at: existing?.at ?? '09:00',
      zone: existing?.zone ?? 'UTC',
      weekday: existing?.weekday ?? 0,
      recipients: existing?.recipients ?? [data.self],
      email: existing?.email ?? false,
      velocity: this.tab === 'Velocity' || (existing?.velocity ?? false),
      sample_project: '',
    };
    const people = new Map(data.members.map((p) => [p.id, p.name]));
    let choices = data.members;
    let search = 0;
    const edit = () =>
      this.open({
        title: 'Schedule report',
        action: 'Review schedule',
        body: () =>
          html` <label
              >Project
              ${selectField(
                'Project',
                draft.project,
                Object.fromEntries(data.projects.map((p) => [p, p])),
                (v) => {
                  const target = data.schedules.find((s) => s.project === v);
                  Object.assign(draft, {
                    project: v,
                    recipients: target?.recipients ?? [data.self],
                    weekday: target?.weekday ?? 0,
                    at: target?.at ?? '09:00',
                    zone: target?.zone ?? 'UTC',
                    email: target?.email ?? false,
                    velocity:
                      this.tab === 'Velocity' || (target?.velocity ?? false),
                  });
                  this.changed();
                }
              )}</label
            >
            ${!data.projects.length ? html`<p>Connect a project in <a href="/console/flows/trackers">Trackers</a> first.</p>` : nothing}
            <div class="record-fields">
              <label
                >Weekday
                ${selectField('Weekday', String(draft.weekday), Object.fromEntries(DAYS.map((d, i) => [i, d])), (v) => (draft.weekday = Number(v)))}</label
              >
              <label
                >Time<input
                  type="time"
                  .value=${draft.at}
                  @input=${(e: Event) => (draft.at = (e.target as HTMLInputElement).value)}
              /></label>
            </div>
            <label
              >Time zone<input
                list="report-zones"
                .value=${draft.zone}
                @input=${(e: Event) => (draft.zone = (e.target as HTMLInputElement).value)}
            /></label>
            <datalist id="report-zones">
              ${((Intl as { supportedValuesOf?: (key: string) => string[] }).supportedValuesOf?.('timeZone') ?? ['UTC']).map((z) => html`<option value=${z}></option>`)}
            </datalist>
            <div>
              <strong>Inbox recipients</strong>
              <p>Choose recipients who can read this project.</p>
              ${
                this.can('view_users')
                  ? html`<label
                      >Find people<input
                        type="search"
                        @input=${async (e: Event) => {
                          const id = ++search;
                          try {
                            const response = await recordRead<ScheduleStatus>(
                              SCHEDULES +
                                '?search=' +
                                encodeURIComponent(
                                  (e.target as HTMLInputElement).value
                                )
                            );
                            if (id === search) {
                              choices = response.members;
                              for (const p of choices) people.set(p.id, p.name);
                              this.changed();
                            }
                          } catch {
                            if (id === search) {
                              choices = [];
                              this.changed();
                            }
                          }
                        }}
                    /></label>`
                  : nothing
              }
              ${[
                ...new Set([
                  data.self,
                  ...draft.recipients,
                  ...choices.map((p) => p.id),
                ]),
              ].map(
                (id) =>
                  html` <label
                    ><input
                      type="checkbox"
                      .checked=${draft.recipients.includes(id)}
                      @change=${(e: Event) => {
                        draft.recipients = (e.target as HTMLInputElement)
                          .checked
                          ? [...draft.recipients, id]
                          : draft.recipients.filter((x) => x !== id);
                        this.changed();
                      }}
                    />${id === data.self ? 'You' : (people.get(id) ?? 'Unavailable member')}
                    · ${draft.project}</label
                  >`
              )}
            </div>
            <details>
              <summary>More options</summary>
              <label
                >Try a report from another repository
                <input
                  type="text"
                  placeholder="Repository"
                  .value=${draft.sample_project}
                  @input=${(e: Event) => (draft.sample_project = (e.target as HTMLInputElement).value.trim())}
                />
              </label>
              <p>Preview the scope without sending a report.</p>
              <label
                ><input
                  type="checkbox"
                  .checked=${draft.velocity}
                  @change=${(e: Event) => (draft.velocity = (e.target as HTMLInputElement).checked)}
                />
                Include a link to this repository’s weekly velocity
                report</label
              >
              ${data.email ? html`<label><input type="checkbox" .checked=${draft.email} @change=${(e: Event) => (draft.email = (e.target as HTMLInputElement).checked)} />Also email a link to recipients who opted in</label>` : html`<p>Email is unavailable. Inbox stays on.</p>`}
            </details>`,
        submit: async () => {
          if (!this.can('edit_flows')) throw Error('Report access changed.');
          if (!data.projects.length)
            throw new DialogProblem('Connect a project first.', {
              href: '/console/flows/trackers',
              label: 'Trackers',
            });
          if (!draft.project) throw Error('Choose a project.');
          if (!draft.recipients.length)
            throw Error('Choose recipients who can read this project.');
          if (!draft.at) throw Error('Choose a time.');
          try {
            new Intl.DateTimeFormat('en', { timeZone: draft.zone });
          } catch {
            throw Error('Choose a known time zone.');
          }
          const preview = await recordRead<Preview>(
            SCHEDULES,
            undefined,
            draft
          ).catch((error: unknown) => {
            if (
              error instanceof Error &&
              error.message.includes('delivery report flow')
            )
              throw new DialogProblem(error.message, {
                href: '/console/flows/new',
                label: 'Create the flow',
              });
            throw error;
          });
          this.open({
            title: 'Review schedule',
            action: 'Schedule report',
            body: () =>
              html` <p>
                  ${preview.replaces ? 'Replace this project’s weekly schedule. ' : ''}Send
                  a weekly report to
                  Inbox${draft.velocity ? ' with a velocity link' : ''}${draft.email ? ' and by email for recipients who opted in' : ''}.
                </p>
                <p>
                  First delivery · ${deliveryTime(preview.next_at, draft.zone)}
                  (${draft.zone})
                </p>
                <h2>What this allows</h2>
                <p>
                  Preloop checks signed-in membership, project access and report
                  access again at delivery. No permissions change.
                </p>
                ${preview.recipients.map(
                  (r) =>
                    html`<section>
                      <strong>${r.id === data.self ? 'You' : r.name}</strong> ·
                      ${r.scope}
                      ${
                        r.samples
                          ? html`<p>
                              Open report ·
                              ${r.samples.open ? 'Allowed' : 'Unavailable'}<br />
                              Download ·
                              ${r.samples.export ? 'Allowed' : 'Unavailable'} ·
                              ${r.cost ? 'Cost included' : 'Cost omitted'}<br />
                              Other projects · Excluded
                              ${r.samples.custom !== undefined ? html`<br />${draft.sample_project} · ${r.samples.custom ? 'Included' : 'Excluded'}` : nothing}
                            </p>`
                          : html`<p>Cannot tell yet.</p>`
                      }
                    </section>`
                )}
                <button @click=${edit}>Edit schedule</button>`,
            submit: async () => {
              if (!this.can('edit_flows'))
                throw Error('Report access changed.');
              const saved = await recordRead<Preview>(SCHEDULES, undefined, {
                ...draft,
                review: preview.review,
              });
              this.invalidate();
              await this.read(SCHEDULES);
              if (
                !this.data?.schedules.some(
                  (s) => s.id === saved.id && s.revision === saved.revision
                )
              )
                throw Error('Could not verify yet. Check again.');
              return 'Schedule saved. Check Delivery after the first send for a receipt.';
            },
          });
        },
      });
    edit();
  };
  private changeMail = async (): Promise<void> => {
    try {
      const current = await getDeliveryReportSubscription();
      const enable = current.opted_out;
      this.open({
        title: 'Change delivery',
        action: enable ? 'Resume email' : 'Stop email',
        body: () =>
          html`<p>
            ${enable ? 'Resume' : 'Stop'} only your report email. The weekly
            schedule and Inbox stay unchanged.
          </p>`,
        submit: async () => {
          await saveDeliveryReportSubscription(!enable);
          const confirmed = await getDeliveryReportSubscription();
          if (confirmed.opted_out === enable)
            throw Error('Could not verify yet. Check again.');
          this.preference = enable;
          this.undoUntil = Date.now() + 600000;
          return enable
            ? 'Your report email is on.'
            : 'Your report email is off.';
        },
      });
    } catch {
      this.open({
        title: 'Change delivery',
        action: 'Retry',
        body: () => html`Could not load your email setting.`,
        submit: this.changeMail,
      });
    }
  };
  render(): unknown {
    if (this.holdResults)
      return this.shell(
        'Checking report access…',
        nothing,
        this.access.notice,
        nothing
      );
    const data = this.data,
      s = data?.schedules[0],
      receipts = data?.receipts ?? [];
    const newest = this.list?.pager?.rows[0];
    const pricedColumn = this.mayReadCost && this.pageConfirmed;
    const status = s
      ? 'Weekly on ' + DAYS[s.weekday] + 's at ' + s.at + ' ' + s.zone + '.'
      : data?.flow
        ? `Scheduled by the flow ${data.flow.name}.`
        : data?.others
          ? 'A weekly report is scheduled for other people.'
          : data?.failing.length
            ? // A failed week below came from a schedule that is gone now (#3357).
              'No weekly report is scheduled now. Weeks from an earlier schedule are listed below.'
            : // The empty table carries the pitch; the header states the fact.
              'No weekly report is scheduled.';
    if (this.tab === 'Velocity')
      return this.shell(
        'Weekly velocity · Two completed weeks of issues, merges and CI.',
        this.can('edit_flows')
          ? this.primary('Schedule report', this.schedule, !data)
          : nothing,
        nothing,
        nothing,
        this.tabs,
        this.tab,
        this.switchTab,
        html`${this.access.notice}<velocity-report></velocity-report
          ><button @click=${this.changeMail}>Change email delivery</button>`
      );
    const filters = html`${pinControl('reports', { days: this.range, state: this.filters.state, restricted: !!this.filters.project })}${selectField('Delivery', String(this.filters.state ?? ''), { '': 'Any state', Delivered: 'Delivered', SUCCEEDED: 'Completed', FAILED: 'Failed', TIMEOUT: 'Timeout', TIMED_OUT: 'Timed out' }, (v) => this.filter('state', v))}
      <details class="advanced">
        <summary>Filters</summary>
        <div class="actions">
          ${selectField('Repository', String(this.filters.project ?? ''), { '': 'All repositories', ...Object.fromEntries((data?.projects ?? []).map((p) => [p, p])) }, (v) => this.filter('project', v))}
          ${selectField(
            'Time range',
            this.range,
            Object.fromEntries(RANGES.map((r) => [r.value, r.label])),
            (v) => {
              this.range = v;
              this.filter(
                'since',
                v === 'all'
                  ? ''
                  : new Date(Date.now() - Number(v) * 86400000).toISOString()
              );
            }
          )}
        </div>
      </details>`;
    return this.shell(
      status,
      this.can('edit_flows')
        ? this.primary('Schedule report', this.schedule, !data)
        : nothing,
      html`${this.access.notice}${data?.flow && !s ? html`<p><a data-report-flow href=${'/console/flows/' + data.flow.id}>Open the scheduled flow</a></p>` : nothing}${data?.failing.map((f) => html`<p role="alert">${f.reason} <a href=${'/console/reports/delivery/' + f.latest_execution_id}>Open failed week</a></p>`)}
      ${this.liveCard(newest)}
      ${this.table(
        'Weekly reports',
        [
          'Week',
          'Delivery',
          'Repository',
          ...(pricedColumn ? ['USD est. per pull request'] : []),
        ],
        (raw) => {
          const r = visibleDeliveryReport(raw, this.mayReadCost);
          const priced = this.pageConfirmed && reportPriceReadable(r);
          const failed = collectionFailed(r),
            sent =
              r.delivered ||
              receipts.some(
                (x) => x.execution_id === r.id && x.status === 'delivered'
              );
          const href = '/console/reports/delivery/' + r.id;
          return {
            id: r.id,
            name: weekName(r.window.from ?? r.started_at, r.window.to),
            href,
            warm: () =>
              warm(this.session, '/delivery-reports/' + r.id + '/summary'),
            facts: [
              badge(
                failed ? 'Failed' : sent ? 'Delivered' : 'Generated',
                failed ? 'danger' : sent ? 'success' : 'neutral'
              ),
              html`<span style="white-space: normal; overflow-wrap: anywhere"
                >${repositoryText(r)}${!failed && this.pageConfirmed && (!pricedColumn || (!r.cost && r.cost_per_pr == null)) ? html` · Report run · ${reportSpend(r)}` : nothing}</span
              >`,
              ...(pricedColumn
                ? [
                    html`<span style="white-space:normal"
                      >${this.figure(r, newest?.id === r.id)}</span
                    >`,
                  ]
                : []),
            ],
            actions: html`<p>
                ${periodLabel(r.window)} ·
                ${r.flow_name ? html`Flow <a href=${'/console/flows/' + r.flow_id}>${r.flow_name}</a> ·` : nothing}
                ${r.shipped}&nbsp;${r.shipped === 1 ? 'pull request' : 'pull requests'}
                · ${r.closed}&nbsp;closed ·
                ${r.closed_unverified}&nbsp;unverified ·
                ${r.proposals}&nbsp;${r.proposals === 1 ? 'proposal' : 'proposals'}
              </p>
              ${priced && !failed ? html`<p>Per pull request · ${Number.isFinite(r.cost_per_pr) ? spendLabel(r.cost_per_pr) : r.cost_withheld === false ? 'Unknown' : 'Unavailable'} · Report run · ${reportSpend(r)}</p>` : nothing}
              <a href=${href}
                >${failed && this.can('execute_flows') ? 'Review and run again' : 'Open delivery report'}</a
              >`,
          };
        },
        'A weekly report brings delivery and cost together.',
        filters
      )}${pricedColumn ? html`<p class="meta">A week with fewer than five priced pull requests shows its total instead of an average.</p>` : nothing}`,
      html`<h2>In this account</h2>
        ${data?.schedules.map(
          (schedule) =>
            html`<div>
              <strong>${schedule.project}</strong>
              <p>
                Next delivery · ${deliveryTime(schedule.next_at, schedule.zone)}
                ${schedule.zone}
              </p>
              ${schedule.last_success ? html`<p>Last delivered · ${day(schedule.last_success)}</p>` : nothing}
              ${schedule.recipients ? html`<p>${schedule.recipients.map((id) => (id === data.self ? 'You' : (data.members.find((m) => m.id === id)?.name ?? 'Member'))).join(', ')}</p>` : nothing}
              ${new Date(schedule.next_at).getTime() < Date.now() - 60000 ? html`<p role="alert">Delivery is overdue.</p>` : nothing}
            </div>`
        )}
        ${receipts.map((r) => html`<p>${r.recipient === data?.self ? 'You' : (data?.members.find((m) => m.id === r.recipient)?.name ?? 'Member')} · ${day(r.at)} · ${r.status === 'delivered' ? html`<a href=${'/console/reports/delivery/' + r.execution_id}>Delivered to Inbox</a>` : r.status === 'access_lost' ? 'Skipped after access changed' : 'Delivery failed'} ${r.email === 'failed' ? '· Email failed' : ''}</p>`)}
        <p>Only people with current project access receive the report.</p>
        <p>Weekly reports cover repository changes and closed issues.</p>
        <a href="/console/delivery">What counts as delivery on Home?</a>
        ${this.pageConfirmed && this.mayReadCost && this.list?.pager?.rows.some(reportPriceReadable) ? html`<a href="/console/spend">Spend</a>` : nothing}
        <details>
          <summary>More</summary>
          <button @click=${this.changeMail}>Change delivery</button>
          ${this.preference !== undefined && Date.now() < this.undoUntil ? html`<button @click=${this.changeMail}>Undo email change</button>` : nothing}
        </details>`,
      this.tabs,
      this.tab,
      this.switchTab
    );
  }
}
