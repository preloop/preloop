import { unreachableSentence } from '../utils/server-contact';
import { disclose } from '../console-motion';
import { pinControl } from './pin-view';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  fetchSection,
  readSection,
  type ActivityDetails,
  type ActivityDigest,
  type ActivityItem,
  type BriefingRange,
  type BriefingSection,
  type DeliveryDetails,
  type DeliveryItem,
  type SectionFilters,
  type InventoryDetails,
  type InventoryRow,
  type GatewayDetails,
} from '../console-briefing-api';
import { repeat } from 'lit/directives/repeat.js';
import { sessionHref, openSessionWindow } from '../utils/session-window';
import { sessionTabLabel } from '../utils/session-title';
import { getNavigation } from '../utils/console-preferences';
import { CONSOLE_PAGE_SIZE } from '../console-paging';
import { readStatus } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { briefingVisit, type BriefingVisit } from '../utils/briefing-visit';
import consoleStyles from '../styles/console-styles.css?inline';
import { auditHref } from '../utils/audit-link';
import {
  activitySentence,
  activityStatus,
  failed,
  OUTPUT_WORDS,
  outputWords,
  plural,
  priorDelta,
  inRange,
  RANGE_LABEL,
} from '../utils/briefing-format';
import { formatCount } from '../utils/count-format';
import { formatUsd } from '../utils/money';
import { relativeTime } from '../utils/relative-time';
import { briefingBodyStyles } from './briefing-trend';
import {
  briefingChart,
  chartStyles,
  failureLanes,
  type Lane,
} from './briefing-chart';
import './briefing-traffic';

type ActivityRead = BriefingSection<ActivityDetails, ActivityItem>;
type DeliveryRead = BriefingSection<DeliveryDetails, DeliveryItem>;

/** Narrow pages show three rows, everything else six, then View all. */
export function visibleRows(width: number): number {
  return width < 768 ? 3 : 6;
}

function granularity(range: BriefingRange): 'hour' | 'day' | 'month' {
  if (range === '24h' || range === 'today') return 'hour';
  return range === '1y' ? 'month' : 'day';
}

/** Where one activity case opens, by kind. Only ids the server returned. */
export function caseHref(item: ActivityItem): string | null {
  const id = encodeURIComponent;
  if (item.approval_id) return '/console/approvals/' + id(item.approval_id);
  if (item.execution_id) return '/console/runs/' + id(item.execution_id);
  if (item.kind === 'session' && item.case_id) return sessionHref(item.case_id);
  return null;
}

function sessionWindow(id: string) {
  return html`<a
    href=${sessionHref(id, null, true)}
    @click=${(event: MouseEvent) => {
      const session = currentConsoleSession();
      if (session?.enabled)
        openSessionWindow(event, session.cache.scope.account, id);
    }}
    >Open in window</a
  >`;
}

function timestamp(at: string) {
  return html`<time
    class="times"
    datetime=${at}
    title=${new Date(at).toLocaleString()}
    >${relativeTime(at)}</time
  >`;
}

function available(group: string, child: string): boolean {
  const nav = getNavigation();
  return (
    !nav || !!nav.children[group as keyof typeof nav.children]?.includes(child)
  );
}

const KIND_OPTIONS: [string, string][] = [
  ['', 'All kinds'],
  ['tool', 'Tool calls'],
  ['approval', 'Approvals'],
  ['run', 'Runs'],
  ['session', 'Sessions'],
  ['audit', 'Audit events'],
];

const listStyles = css`
  ul.feed {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  ul.feed > li {
    border-top: 1px solid var(--console-hairline);
  }
  .item {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    align-items: baseline;
    gap: var(--sl-spacing-medium);
    min-height: 2rem;
    padding: 0;
  }
  .item > * {
    min-width: 0;
  }
  button.disclose::before {
    content: '›';
    margin-inline-end: var(--sl-spacing-small);
    color: var(--console-meta-color);
  }
  button.disclose[aria-expanded='true']::before {
    content: '⌄';
  }
  .item .what {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .item .what.failed::before {
    content: '';
    display: inline-block;
    inline-size: 6px;
    block-size: 6px;
    border-radius: 50%;
    background: var(--sl-color-danger-500);
    margin-inline-end: var(--sl-spacing-x-small);
    vertical-align: middle;
  }
  .times {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  button.disclose {
    font: inherit;
    color: inherit;
    text-align: start;
    background: none;
    border: 0;
    padding: 0;
    cursor: pointer;
    min-height: 2rem;
    padding-block: 2px;
  }
  button.disclose:hover .label {
    text-decoration: underline;
  }
  .evidence {
    padding: 0 0 var(--sl-spacing-small);
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
    font-size: var(--console-text-meta);
  }
  .evidence .meta {
    flex-basis: 100%;
  }
  @media (max-width: 767px) {
    .item {
      grid-template-columns: minmax(0, 1fr) auto;
    }
    .item .cost {
      grid-row: 2;
      grid-column: 1/-1;
    }
    .item .cost:empty {
      display: none;
    }
    .item {
      row-gap: 0;
    }
    .item .cost:not(:empty) {
      padding-bottom: var(--sl-spacing-small);
    }
  }
  @media (max-width: 767px), (pointer: coarse) {
    button.disclose {
      min-height: 44px;
    }
  }
`;

/**
 * The overview response already contains the first six items and the exact
 * (or explicitly capped) totals. Keep one continuation in memory, retaining
 * just its cursor trail for Previous. A cursor freezes the server's window.
 */
abstract class WorkFeed<
  T extends ActivityRead | DeliveryRead,
> extends LitElement {
  @property({ attribute: false }) data?: T;
  @property({ attribute: false }) selection?: Record<string, string>;
  @property({ type: String }) range: BriefingRange = '30d';
  @state() protected cap = visibleRows(window.innerWidth);
  @state() protected current?: T;
  @state() protected offset = 0;
  @state() protected loading = false;
  @state() protected failedRead = false;
  @state() protected open = '';
  @state() private incoming?: T;
  protected trail: string[] = [];
  protected cache = currentConsoleSession()?.cache;
  private first?: T;
  private abort?: AbortController;
  private pageAbort?: AbortController;
  private onResize = (): void => {
    this.cap = visibleRows(window.innerWidth);
  };
  protected abstract get filters(): SectionFilters;
  protected abstract get section(): 'activity' | 'delivery';
  protected get filtering(): boolean {
    return Object.keys(this.filters).length !== 0;
  }

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('resize', this.onResize);
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener('resize', this.onResize);
    this.abort?.abort();
    this.pageAbort?.abort();
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('range') || changed.has('data')) {
      const previous = changed.get('data') as T | undefined;
      const reset =
        previous &&
        (previous.scope !== this.data?.scope || previous.range !== this.range);
      void this.reread(!reset);
    }
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    if (changed.has('current'))
      this.dispatchEvent(
        new CustomEvent('feed-summary', {
          detail: this.filtering ? this.current : undefined,
        })
      );
  }

  private accept(read: T, preserve: boolean): void {
    // Do not reorder or remove a focused row, or move someone back from a
    // later page. The new first page is one explicit action away.
    if (
      preserve &&
      this.first &&
      (this.trail.length ||
        this.offset ||
        this.pageAbort ||
        ((this.open || this.shadowRoot?.activeElement?.closest('li')) &&
          this.first.items[0]?.id !== read.items[0]?.id))
    ) {
      this.incoming = read;
      return;
    }
    this.first = read;
    this.current = read;
    this.incoming = undefined;
    if (!read.items.some((row) => row.id === this.open)) this.open = '';
  }

  protected resetPages(): void {
    this.pageAbort?.abort();
    this.pageAbort = undefined;
    this.trail = [];
    this.first = this.current = this.incoming = undefined;
    this.offset = 0;
    this.open = '';
  }

  protected fail(error: unknown): void {
    const status = readStatus(error);
    if (status === 401 || status === 403) this.cache?.dispose();
    if (status === 401 || status === 403 || status === 409 || status === 422) {
      this.resetPages();
      this.cache?.invalidate('console.briefing.' + this.section);
      this.dispatchEvent(new CustomEvent('feed-denied'));
    }
    this.failedRead = true;
  }

  /** Refresh the chart and its rows under one predicate. */
  protected async reread(preserve = false): Promise<void> {
    const previous = this.abort;
    this.failedRead = false;
    if (!preserve) this.resetPages();
    this.loading = !!this.pageAbort;
    if (!this.filtering) {
      previous?.abort();
      if (this.data) this.accept(this.data, preserve);
      return;
    }
    const abort = (this.abort = new AbortController());
    this.loading = true;
    const { hit, refresh } = readSection<T>(
      this.cache,
      this.section,
      this.range,
      this.filters,
      abort.signal
    );
    // Subscribe before releasing the old observer. A parent refresh can
    // request the same page while its first fetch is still in flight.
    previous?.abort();
    if (hit && !this.current) this.accept(hit, preserve);
    try {
      const fresh = await refresh;
      if (!abort.signal.aborted) this.accept(fresh, preserve);
    } catch (error) {
      if (!abort.signal.aborted) this.fail(error);
    } finally {
      if (!abort.signal.aborted) this.loading = !!this.pageAbort;
    }
  }

  protected async page(trail: string[], offset: number): Promise<void> {
    const cursor = trail[trail.length - 1];
    const abort = (this.pageAbort = new AbortController());
    this.loading = true;
    this.failedRead = false;
    try {
      const read = cursor
        ? await fetchSection<T>(
            this.section,
            this.range,
            { ...this.filters, limit: CONSOLE_PAGE_SIZE },
            cursor,
            abort.signal
          )
        : this.first;
      if (abort.signal.aborted || !read) return;
      this.trail = trail;
      this.current = read;
      this.offset =
        offset < 0
          ? Math.floor(Math.max(0, read.items.length - 1) / this.cap) * this.cap
          : offset;
      this.open = '';
    } catch (error) {
      if (abort.signal.aborted) return;
      if (readStatus(error) === 409) {
        this.resetPages();
        this.retry();
      } else this.fail(error);
    } finally {
      if (!abort.signal.aborted) {
        this.pageAbort = undefined;
        this.loading = false;
      }
    }
  }

  protected retry(): void {
    if (this.filtering) void this.reread();
    else {
      this.failedRead = false;
      this.dispatchEvent(new CustomEvent('refresh-feed'));
    }
  }

  protected navigation() {
    const read = this.current;
    if (!read) return nothing;
    const next = read.next_cursor;
    const more = this.offset + this.cap < read.items.length;
    return html` ${
      this.incoming
        ? html`<button
            class="link"
            @click=${() => {
              const latest = this.incoming!;
              this.resetPages();
              this.accept(latest, false);
            }}
          >
            ${this.section === 'activity' ? 'New activity' : 'Latest outputs'}
          </button>`
        : nothing
    }
    ${
      this.offset || this.trail.length
        ? html`<button
            class="link"
            ?disabled=${this.loading}
            @click=${() => {
              if (this.offset)
                this.offset = Math.max(0, this.offset - this.cap);
              else void this.page(this.trail.slice(0, -1), -1);
            }}
          >
            Previous
          </button>`
        : nothing
    }
    ${
      more || next
        ? html`<button
            class="link"
            ?disabled=${this.loading}
            @click=${() => {
              if (more) this.offset += this.cap;
              else if (next) void this.page([...this.trail, next], 0);
            }}
          >
            Show more
          </button>`
        : nothing
    }`;
  }
}

/** Failed calls and failed runs in one number, naming the runs among them. */
function errorText(counts: NonNullable<ActivityDetails['counts']>): string {
  const runs = counts.failed_runs ?? 0;
  const text = plural(counts.errors + runs, 'error');
  return runs ? `${text} (${plural(runs, 'failed run')})` : text;
}

/**
 * Activity, expanded: tool call totals and the histogram with All, Errors
 * and Work; one newest-first list of case sentences, filtered by kind or
 * agent; adjacent calls of one tool folded with their count; each row expands
 * to its evidence, links and Copy id; the record line closes the section.
 */
@customElement('briefing-activity')
export class BriefingActivity extends WorkFeed<ActivityRead> {
  protected get section() {
    return 'activity' as const;
  }
  @property({ attribute: false }) gateway?: BriefingSection<GatewayDetails>;
  @state() private filter: 'all' | 'errors' | 'work' = 'all';
  @state() private kind = '';
  @state() private agent = '';
  @state() private copyFailed = false;
  /** The whole list is open under the digest. */
  @state() private every = false;

  private visit?: BriefingVisit;
  @state() private copied = '';
  /** Names are limited to the authorized pages of this visit. */
  @property({ type: Number }) agentCount = 0;
  private agents = new Map<string, string>();
  @state() private directory?: BriefingSection<InventoryDetails, InventoryRow>;
  private agentTrail: string[] = [];
  @state() private loadingAgents = false;
  @state() private agentError = false;
  private agentRequest?: AbortController;

  @state() private totals?: ActivityRead;
  @state() private totalsRequest?: AbortController;
  @state() private totalsError = false;

  private async showTotals(): Promise<void> {
    const read = this.current;
    if (
      !read?.details.totals_deferred ||
      this.totalsRequest ||
      this.loading ||
      this.filtering
    )
      return;
    const request = (this.totalsRequest = new AbortController());
    this.totalsError = false;
    const cursor = this.trail[this.trail.length - 1];
    const stale = () =>
      request.signal.aborted ||
      this.current !== read ||
      this.cache !== currentConsoleSession()?.cache;
    try {
      const full = cursor
        ? await fetchSection<ActivityRead>(
            'activity',
            this.range,
            { lean: 'false', limit: CONSOLE_PAGE_SIZE },
            cursor,
            request.signal
          )
        : await readSection<ActivityRead>(
            this.cache,
            'activity',
            this.range,
            { lean: 'false' },
            request.signal
          ).refresh;
      if (stale()) return;
      if (full.scope !== read.scope || full.details.personal) {
        this.resetPages();
        this.dispatchEvent(new CustomEvent('feed-denied'));
        return;
      }
      if (full.details.counts?.total == null) this.totalsError = true;
      else this.totals = full;
    } catch (error) {
      if (stale()) return;
      if ([401, 403, 409, 422].includes(readStatus(error) ?? 0))
        this.fail(error);
      else this.totalsError = true;
    } finally {
      if (this.totalsRequest === request) this.totalsRequest = undefined;
    }
  }

  private async browseAgents(trail: string[]): Promise<void> {
    this.agentRequest?.abort();
    const abort = (this.agentRequest = new AbortController());
    this.loadingAgents = true;
    this.agentError = false;
    try {
      const data = await fetchSection<
        BriefingSection<InventoryDetails, InventoryRow>
      >(
        'inventory/page',
        this.range,
        {
          tab: 'agents',
          sort: 'name',
          direction: 'asc',
          limit: CONSOLE_PAGE_SIZE,
        },
        trail[trail.length - 1],
        abort.signal
      );
      if (!abort.signal.aborted && data.details.tab === 'agents') {
        this.agentTrail = trail;
        this.directory = data;
      }
    } catch (error) {
      if (abort.signal.aborted) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) this.cache?.dispose();
      this.agentError = true;
      this.directory = undefined;
      this.agentTrail = [];
    } finally {
      if (!abort.signal.aborted) this.loadingAgents = false;
    }
  }

  private chooseAgent(event: Event): void {
    const select = event.target as HTMLSelectElement;
    const value = select.value;
    if (value === ':more' || value === ':previous') {
      select.value = this.agent;
      const cursor = this.directory?.next_cursor;
      void this.browseAgents(
        value === ':previous'
          ? this.agentTrail.slice(0, -1)
          : cursor
            ? [...this.agentTrail, cursor]
            : []
      );
      return;
    }
    this.agent = value;
    void this.reread();
  }

  private restore?: { trail: string[]; offset: number; open: string };
  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    listStyles,
    chartStyles,
    // Activity only (Delivery keeps its own rhythm): room between the
    // filters, the histogram and the feed, and readable row height.
    css`
      @container (width > 48rem) {
        .chart-grid {
          grid-template-rows: auto 1fr;
          row-gap: var(--sl-spacing-small);
        }
        .chart-grid > figure {
          grid-area: 1 / 2 / 3 / 3;
        }
        .events {
          grid-area: 2 / 1;
          min-width: 0;
        }
      }
      @container (max-width: 48rem) {
        .chart-grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      .bar {
        margin-bottom: var(--sl-spacing-medium);
      }
      h3 {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        font-weight: 600;
        color: var(--console-meta-color);
      }
      button.every {
        margin-top: var(--sl-spacing-small);
      }
      ul.feed.all {
        margin-top: var(--sl-spacing-small);
      }
      .item {
        min-height: 2.5rem;
        padding-block: var(--sl-spacing-2x-small);
        align-items: center;
      }
      .evidence {
        padding: 0 0 var(--sl-spacing-medium) var(--sl-spacing-large);
        line-height: var(--sl-line-height-normal);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (this.selection) {
      const { kind, filter, agent_id } = this.selection;
      this.kind = kind ?? '';
      this.agent = agent_id ?? '';
      this.filter = filter === 'errors' || filter === 'work' ? filter : 'all';
      if (this.agent) this.agents.set(this.agent, 'Selected agent');
    }
    this.visit = briefingVisit();
    const saved = this.visit?.activity;
    if (saved?.range === this.range) {
      this.filter = saved.filter;
      this.kind = saved.kind;
      this.agent = saved.agent;
      if (saved.agent) this.agents.set(saved.agent, saved.agentName);
      this.restore = saved;
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.totalsRequest?.abort();
    this.agentRequest?.abort();
    if (
      !this.visit ||
      !this.cache ||
      this.cache !== currentConsoleSession()?.cache
    )
      return;
    this.visit.activity = this.failedRead
      ? undefined
      : {
          range: this.range,
          filter: this.filter,
          kind: this.kind,
          agent: this.agent,
          agentName: this.agents.get(this.agent) ?? '',
          open: this.open,
          trail: this.trail,
          offset: this.offset,
        };
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    super.willUpdate(changed);
    if (changed.has('current') || changed.has('range')) {
      this.totalsRequest?.abort();
      this.totalsRequest = undefined;
      this.totals = undefined;
      this.totalsError = false;
    }
    if (changed.has('range') || !this.agentCount || this.failedRead) {
      this.agentRequest?.abort();
      this.agentTrail = [];
      this.directory = undefined;
      this.loadingAgents = false;
    }
    const selected = this.agents.get(this.agent);
    this.agents.clear();
    if (selected && !this.failedRead) this.agents.set(this.agent, selected);
    for (const entry of this.directory?.items ?? [])
      if (entry.name) this.agents.set(entry.id, entry.name);
    if (this.failedRead) return;
    for (const item of [
      ...(this.data?.items ?? []),
      ...(this.current?.items ?? []),
    ])
      if (item.agent_id && item.agent_name)
        this.agents.set(item.agent_id, item.agent_name);
  }

  protected updated(changed: Map<PropertyKey, unknown>): void {
    super.updated(changed);
    if (!this.restore || !this.current || this.loading) return;
    const saved = this.restore;
    this.restore = undefined;
    // Avoid reloading the already visible preview on a normal return.
    if (!saved.trail.length && !saved.offset && !saved.open) return;
    this.every = true;
    void this.page(saved.trail, saved.offset).then(() => {
      if (!this.isConnected || this.failedRead) return;
      if (this.current?.items.some((item) => item.id === saved.open))
        this.open = saved.open;
    });
  }

  protected get filters(): SectionFilters {
    return {
      ...(this.kind ? { kind: this.kind } : {}),
      ...(this.filter !== 'all' ? { filter: this.filter } : {}),
      ...(this.agent ? { agent_id: this.agent } : {}),
    };
  }

  /** The row's See failures: the list, failures only. */
  async showFailures(): Promise<void> {
    if (this.filter !== 'errors') {
      this.filter = 'errors';
      this.kind = '';
      this.agent = '';
      void this.reread();
    }
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLSelectElement>('select')
      ?.focus({ preventScroll: true });
  }

  /** Exceptions first, then one line per caller for everything routine. */
  private digest(read: ActivityRead, digest: ActivityDigest) {
    const { exceptions, more, routine } = digest;
    return html`${
        exceptions.length
          ? html`<h3>Failed, refused or waiting</h3>
              <ul class="feed">
                ${repeat(
                  exceptions,
                  (item) => item.kind + ':' + item.id,
                  (item) => this.row(item, read)
                )}
              </ul>
              ${
                more
                  ? html`<button
                      class="link"
                      @click=${() => void this.showFailures()}
                    >
                      ${plural(more, 'more kind', 'more kinds')}
                    </button>`
                  : nothing
              }`
          : html`<p class="note">
              Nothing failed, was refused or is waiting in the newest
              ${plural(digest.events, 'event')}.
            </p>`
      }
      ${
        routine.length
          ? html`<h3>Went as planned</h3>
              <ul class="feed">
                ${routine.map((line) => {
                  const calls = Math.max(line.calls, line.allowed);
                  const name =
                    line.agent_name || line.actor_name || 'Other activity';
                  const words = [
                    ...(calls
                      ? [
                          `${plural(calls, 'call')} ${line.allowed >= line.calls ? 'allowed' : 'ran'}`,
                        ]
                      : []),
                    ...(line.other
                      ? [
                          calls
                            ? plural(line.other, 'other event')
                            : plural(line.other, 'event'),
                        ]
                      : []),
                  ].join(', ');
                  return html`<li>
                    <div class="item">
                      <span class="what"
                        >${
                          line.agent_id
                            ? html`<a
                                href=${'/console/agents/' + encodeURIComponent(line.agent_id)}
                                >${name}</a
                              >`
                            : name
                        }
                        · ${words}</span
                      >
                      <span class="times cost"></span>
                      ${timestamp(line.at)}
                    </div>
                  </li>`;
                })}
              </ul>`
          : nothing
      }
      <button
        class="link every"
        aria-expanded=${this.every ? 'true' : 'false'}
        @click=${() => (this.every = !this.every)}
      >
        ${this.every ? 'Hide the full list' : 'Show every event'}
      </button> `;
  }

  private async copy(id: string): Promise<void> {
    this.copyFailed = false;
    try {
      await navigator.clipboard.writeText(id);
      this.copied = id;
    } catch {
      this.copyFailed = true;
      this.copied = '';
    }
  }

  private evidence(item: ActivityItem, read: ActivityRead) {
    const open = caseHref(item);
    const audit = item.audit_id
      ? auditHref({
          event: item.audit_id,
          since: read.since,
          until: read.until,
          occurredAt: item.at,
        })
      : null;
    return html`<div class="evidence" id=${'ev-' + item.id}>
      <span class="meta"
        >${activityStatus(item) || 'No state recorded'} ·
        ${new Date(item.at).toLocaleString()}${
          item.count > 1
            ? ` · ${plural(item.count, item.kind === 'tool' ? 'call' : 'event')}, newest first`
            : nothing
        }${
          item.estimated_cost != null
            ? html` · ${formatUsd(item.estimated_cost)} est.`
            : nothing
        }</span
      >
      ${
        item.tool_set
          ? html`<span
              >The tool set ${item.tool_set} does not include this tool. An
              administrator can add it.</span
            >`
          : nothing
      }
      ${
        item.unreachable != null
          ? html`<span
              >${unreachableSentence(item.unreachable, item.subject || 'called')}
              <a href="/console/tools">Open Tools</a></span
            >`
          : nothing
      }
      ${open ? html`<a href=${open}>Open case</a>` : nothing}
      ${item.kind === 'session' && item.case_id ? sessionWindow(item.case_id) : nothing}
      ${this.copyFailed ? html`<span role="alert">Could not copy. ID ${item.id}</span>` : nothing}
      ${
        item.ids.length > 1
          ? html`<details>
              <summary>Event IDs · ${item.ids.length} of ${item.count}</summary>
              ${item.ids.map((id) => html`<div>${audit ? html`<a href=${auditHref({ event: id, since: read.since, until: read.until })}>${id}</a>` : id}</div>`)}
            </details>`
          : nothing
      }
      ${
        item.flow_id
          ? html`<a href=${'/console/flows/' + encodeURIComponent(item.flow_id)}
              >Flow</a
            >`
          : nothing
      }
      ${
        item.agent_id
          ? html`<a
              href=${'/console/agents/' + encodeURIComponent(item.agent_id)}
              >${item.agent_name ?? 'Agent'}</a
            >`
          : nothing
      }
      ${audit ? html`<a href=${audit}>Audit event</a>` : nothing}
      <button class="link" @click=${() => this.copy(item.id)}>
        ${this.copied === item.id ? 'Copied' : 'Copy id'}
      </button>
    </div>`;
  }

  private row(item: ActivityItem, read: ActivityRead) {
    const open = this.open === item.id;
    const tab = item.kind === 'session' ? sessionTabLabel(item) : '';
    return html`<li data-event=${item.id}>
      <div class="item">
        <button
          class="disclose"
          aria-expanded=${open ? 'true' : 'false'}
          aria-controls=${'ev-' + item.id}
          @click=${() => (this.open = open ? '' : item.id)}
        >
          <span class="what ${failed(item.status) ? 'failed' : ''}"
            ><span class="label"
              >${tab ? tab + ' · ' : ''}${activitySentence(item)}</span
            >${
              item.count > 1
                ? html` <span class="meta">×${formatCount(item.count)}</span>`
                : nothing
            }</span
          >
        </button>
        <span class="times cost"
          >${
            item.estimated_cost != null
              ? formatUsd(item.estimated_cost) + ' est.'
              : ''
          }</span
        >
        ${timestamp(item.at)}
      </div>
      ${disclose(open, () => this.evidence(item, read))}
    </li>`;
  }

  render() {
    const read = this.current ?? this.data;
    if (!read) return nothing;
    const counts = this.current?.details.counts;
    const record = this.totals?.details.counts ?? counts;
    const histogram = this.current?.details.histogram;
    const items = this.current?.items ?? [];
    const shown = items.slice(this.offset, this.offset + this.cap);
    const model = this.gateway?.details.planes?.model;
    const tool = this.gateway?.details.planes?.tool;
    const series: Lane[] = [];
    const extra: Lane[] = [];
    // Rolling windows start a few milliseconds apart. Compare UTC buckets,
    // including the partial first bucket, rather than request timestamps.
    const precision = { month: 7, day: 10, hour: 13 }[granularity(read.range)];
    if (
      !this.filtering &&
      model?.requests_series &&
      this.gateway?.buckets.length === read.buckets.length &&
      this.gateway.buckets.every(
        (t, i) => t.slice(0, precision) === read.buckets[i].slice(0, precision)
      )
    ) {
      series.push(
        ...failureLanes(
          'Model requests',
          model.requests_series,
          model.failed_series
        )
      );
    }
    if (histogram) {
      if (this.filter === 'errors') {
        series.push({
          name: 'Errors',
          danger: true,
          values: histogram.errors.map((n, i) => {
            const runs = histogram.failed_runs?.[i];
            return n == null && runs == null ? null : (n ?? 0) + (runs ?? 0);
          }),
        });
      } else if (this.filter === 'work')
        series.push({ name: 'Work', values: histogram.work });
      else {
        if (
          (!this.kind || this.kind === 'tool') &&
          (counts?.calls || (!this.filtering && tool))
        )
          series.push(
            ...failureLanes('Tool calls', histogram.calls, histogram.errors)
          );
        if (histogram.sessions)
          series.push({ name: 'Sessions', values: histogram.sessions });
        if (!counts?.calls && histogram.total && this.kind !== 'session')
          series.push({ name: 'Cases', values: histogram.total });
        if (histogram.failed_runs?.some((n) => n))
          extra.push({
            name: 'Failed runs',
            values: histogram.failed_runs,
            danger: true,
          });
      }
    }
    const audit = !read.details.personal && available('audit', 'events');
    // A filter or a later page is the list the person asked for.
    const digest =
      !this.filtering && !this.offset && !this.trail.length
        ? this.current?.details.digest
        : undefined;
    const list = !digest || this.every;
    return html`<div class="chart-grid">
      <div>
        <div class="bar">
          <select
            aria-label="Show"
            .value=${this.filter}
            @change=${(e: Event) => {
              this.filter = (e.target as HTMLSelectElement).value as
                'all' | 'work' | 'errors';
              void this.reread();
            }}
          >
            <option value="all" ?selected=${this.filter === 'all'}>All</option>
            <option value="errors" ?selected=${this.filter === 'errors'}>
              Errors
            </option>
            <option value="work" ?selected=${this.filter === 'work'}>
              Work
            </option>
          </select>
          <select
            aria-label="Kind"
            .value=${this.kind}
            @change=${(e: Event) => {
              this.kind = (e.target as HTMLSelectElement).value;
              void this.reread();
            }}
          >
            ${KIND_OPTIONS.map(
              ([value, label]) =>
                html`<option value=${value} ?selected=${value === this.kind}>
                  ${label}
                </option>`
            )}
          </select>
          ${
            this.agents.size || this.agentCount || this.agent
              ? html`<select
                  aria-label="Agent"
                  .value=${this.agent}
                  aria-busy=${this.loadingAgents}
                  @change=${this.chooseAgent}
                >
                  <option value="" ?selected=${!this.agent}>All agents</option>
                  ${[...this.agents].map(
                    ([id, name]) =>
                      html`<option value=${id} ?selected=${id === this.agent}>
                        ${name}
                      </option>`
                  )}
                  ${this.agentTrail.length ? html`<option value=":previous">Previous agents…</option>` : nothing}
                  ${this.directory?.next_cursor || (!this.directory && this.agentCount > this.agents.size) ? html`<option value=":more">Browse more agents…</option>` : nothing}
                </select>`
              : nothing
          }
          ${this.filtering ? pinControl('activity', { ...this.filters, range: this.range }) : nothing}
          ${this.loadingAgents ? html`<span role="status">Loading agents…</span>` : this.agentError ? html`<button class="link" @click=${() => this.browseAgents([])}>Retry agents</button>` : nothing}
          <span class="meta">
            ${
              counts
                ? html`${this.filtering && counts.total != null ? plural(counts.total, 'event') + ' · ' : ''}${plural(counts.calls, 'call')}
                  · ${errorText(counts)} · ${formatCount(counts.work)} work`
                : nothing
            }
            ·
            ${RANGE_LABEL[read.range]}${
              read.details.personal ? ' · Only your activity' : ''
            }</span
          >
        </div>
        ${tool && (this.filtering || read.details.personal || tool.failed !== counts?.errors || tool.requests !== counts?.calls) ? html`<p class="meta">Account · ${plural(tool.requests, 'tool call')} · ${plural(tool.failed, 'failure')}</p>` : nothing}
        ${model ? html`<p class="meta">Account · ${plural(model.requests, 'model request')} · ${plural(model.failed, 'failure')}${model.rate_limited ? html` · ${plural(model.rate_limited, 'rate-limited request')}` : nothing}</p>` : nothing}
        ${this.gateway && model?.failures?.length ? html`<briefing-gateway traffic .data=${this.gateway}></briefing-gateway>` : nothing}
      </div>
      ${briefingChart(read, series, 'Activity per ' + granularity(read.range), 'Blank means not measured.', extra)}
      <div class="events">
        <div class=${this.loading ? 'busy' : ''} aria-busy=${this.loading}>
          ${
            this.failedRead
              ? html`<p class="error" role="alert">
                  This list could not load.
                  <button class="link" @click=${() => this.retry()}>
                    Retry
                  </button>
                </p>`
              : nothing
          }
          ${digest ? this.digest(read, digest) : nothing}
          ${
            !list
              ? nothing
              : shown.length
                ? html`<ul class="feed all">
                    ${repeat(
                      shown,
                      (item) => item.kind + ':' + item.id,
                      (item) => this.row(item, read)
                    )}
                  </ul>`
                : this.failedRead
                  ? nothing
                  : this.loading
                    ? html`<p class="note" role="status">Loading activity…</p>`
                    : html`<p class="note">
                        Nothing matches these filters ${inRange(read.range)}.
                        ${
                          this.filtering
                            ? html`<button
                                class="link"
                                @click=${() => {
                                  this.filter = 'all';
                                  this.kind = '';
                                  this.agent = '';
                                  void this.reread();
                                }}
                              >
                                Clear filters
                              </button>`
                            : nothing
                        }
                      </p>`
          }
        </div>
        <div class="bar" style="margin: var(--sl-spacing-small) 0 0">
          <span class="meta">
            ${
              list && read.coverage.fold_capped
                ? 'Folded counts stop at 500 events. '
                : nothing
            }${
              record?.decided != null && record.sessions != null
                ? html`${this.totals && record.total != null ? html`${plural(record.total, 'event')} · ` : nothing}${plural(record.decided, 'decision')}
                  ·
                  ${plural(record.sessions, 'session')}${audit && record.audit != null ? ' · ' + plural(record.audit, 'audit event') : ''}${this.totals ? html` · as of ${new Date(this.totals.until).toLocaleString()}` : nothing}`
                : !list
                  ? digest
                    ? `From the newest ${plural(digest.events, 'event')}.`
                    : nothing
                  : this.current?.details.totals_deferred
                    ? html`${this.totalsError ? html`<span role="alert">Could not load event totals.</span>` : nothing}
                        <button
                          class="link"
                          ?disabled=${this.loading || !!this.totalsRequest}
                          @click=${this.showTotals}
                        >
                          ${this.totalsRequest ? 'Counting…' : 'Count decisions, sessions and audit events'}
                        </button>`
                    : 'Decided approvals, sessions and audit events stay in the record.'
            }
          </span>
          <span class="end">
            ${list ? this.navigation() : nothing}
            ${
              audit
                ? html`<a
                    href=${auditHref({ since: read.since, until: read.until })}
                    >Open audit log</a
                  >`
                : available('sessions', 'sessions')
                  ? html`<a href="/console/sessions">Open sessions</a>`
                  : nothing
            }
          </span>
        </div>
      </div>
    </div>`;
  }
}

/** Where one output opens: its run, its session, its case or its costs. */
export function outputHref(item: DeliveryItem): string | null {
  const id = encodeURIComponent;
  if (item.execution_id) return '/console/runs/' + id(item.execution_id);
  if (item.session_id) return sessionHref(item.session_id);
  if (item.approval_id) return '/console/approval/' + id(item.approval_id);
  if (item.pull_request)
    return '/console/spend?group=pull_request&pr=' + id(item.pull_request);
  if (item.flow_id) return '/console/flows/' + id(item.flow_id);
  return null;
}

/**
 * Delivery, expanded: change from the previous period, the histogram,
 * counts by kind with their change, the estimated cost per output and the
 * attributable share, the recent outputs with links, the flow and the
 * Delivery report. Unpriced work reads as unknown cost, never as free.
 */
@customElement('briefing-delivery')
export class BriefingDelivery extends WorkFeed<DeliveryRead> {
  protected get section() {
    return 'delivery' as const;
  }
  protected get filters(): SectionFilters {
    if (!this.kind && !this.recorded) return {};
    const measure = this.recorded ? 'recorded' : 'definition';
    if (!this.kind) return { measure };
    return this.kind.startsWith('outcome:')
      ? { measure, outcome_id: this.kind.slice(8) }
      : { measure, kind: this.kind };
  }
  connectedCallback(): void {
    super.connectedCallback();
    if (this.selection) {
      const { kind, outcome_id, measure } = this.selection;
      // Pins created before account definitions always describe recorded outputs.
      this.recorded = measure !== 'definition';
      this.kind = outcome_id ? 'outcome:' + outcome_id : (kind ?? '');
    }
  }
  @state() private recorded = false;
  /** Only account managers can replace a definition. */
  @property({ type: String }) manageHref: string | null = null;
  @state() private kind = '';
  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    listStyles,
    chartStyles,
    css`
      .kinds {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-large);
        margin: 0 0 var(--sl-spacing-small);
      }
    `,
  ];

  render() {
    const base = this.data;
    if (!base) return nothing;
    const read = this.current ?? base;
    const d = this.recorded ? read.details : base.details;
    const counts = Object.entries(d.counts ?? {}).filter(([, n]) => n > 0);
    const dropped = !!(read.coverage.floor || read.coverage.prior_floor);
    const outcomes = Object.entries(d.outcomes ?? {});
    const waiting = !this.current;
    const delta =
      waiting || read.coverage.floor || read.coverage.prior_floor
        ? null
        : priorDelta(read.headline, read.prior, read.range);
    const per = read.details.per_output_usd;
    const units = read.details;
    const spend = new URLSearchParams({
      group: 'pull_request',
      start: read.since,
      end: read.until,
    });
    const total = read.details.total ?? read.headline ?? 0;
    const attributed = waiting ? undefined : read.details.attributed;
    const items = waiting
      ? []
      : read.items.slice(this.offset, this.offset + this.cap);
    return html`<div class="chart-grid">
        <div>
          <div class="bar">
            ${
              base.details.revision != null
                ? html`<select
                    aria-label="Delivery measure"
                    @change=${(event: Event) => {
                      this.recorded =
                        (event.target as HTMLSelectElement).value ===
                        'recorded';
                      this.kind = '';
                      void this.reread();
                    }}
                  >
                    <option value="definition" ?selected=${!this.recorded}>
                      Account definition
                    </option>
                    <option value="recorded" ?selected=${this.recorded}>
                      Recorded outputs
                    </option>
                  </select>`
                : nothing
            }
            ${
              this.kind || counts.length > 1 || outcomes.length
                ? html`<select
                    aria-label="Output"
                    .value=${this.kind}
                    @change=${(e: Event) => {
                      this.kind = (e.target as HTMLSelectElement).value;
                      void this.reread();
                    }}
                  >
                    <option value="" ?selected=${!this.kind}>
                      All outputs
                    </option>
                    ${
                      this.kind &&
                      !counts.some(([k]) => k === this.kind) &&
                      !outcomes.some(([id]) => 'outcome:' + id === this.kind)
                        ? html`<option value=${this.kind} selected>
                            ${OUTPUT_WORDS[this.kind]?.[1] ?? 'Selected outcome'}
                          </option>`
                        : nothing
                    }
                    ${counts.map(
                      ([kind]) =>
                        html`<option
                          value=${kind}
                          ?selected=${kind === this.kind}
                        >
                          ${OUTPUT_WORDS[kind]?.[1] ?? kind}
                        </option>`
                    )}
                    ${outcomes.map(([id, n], i) => html`<option value=${'outcome:' + id} ?selected=${this.kind === 'outcome:' + id}>Outcome ${i + 1} · ${formatCount(n)}</option>`)}
                  </select>`
                : nothing
            }
            ${this.filtering ? pinControl('delivery', { ...this.filters, range: this.range }) : nothing}
            <span class="meta"
              >${RANGE_LABEL[read.range]}${delta ? ' · ' + delta : ''}${
                read.coverage.floor
                  ? ' · At least, capped at 2,000 per source'
                  : ''
              }</span
            >
            <span class="end">
              ${
                this.manageHref
                  ? html`<a href=${this.manageHref}>Manage delivery</a>`
                  : d.can_view_report
                    ? html`<a href="/console/reports/delivery"
                        >Open delivery report</a
                      >`
                    : base.details.can_view_definition
                      ? html`<a href="/console/delivery">View definition</a>`
                      : 'per_review_usd' in units
                        ? html`<a href=${'/console/spend?' + spend}
                            >Open in Spend</a
                          >`
                        : nothing
              }
            </span>
          </div>
          ${
            units.per_pull_request_usd != null || units.per_review_usd != null
              ? html`<div class="kinds">
                  ${
                    units.per_pull_request_usd != null
                      ? html`<span
                            >Merged pull requests <b>${units.merged}</b></span
                          ><span
                            >Counted in the figure <b>${units.counted}</b></span
                          ><span
                            >Per merged pull request
                            <b
                              >${formatUsd(units.per_pull_request_usd)} est.</b
                            ></span
                          >`
                      : nothing
                  }
                  ${units.per_review_usd != null ? html`<span title="From the runs that posted a review">Cost per review <b>${formatUsd(units.per_review_usd)} est.</b></span>` : nothing}
                </div>`
              : nothing
          }
          ${
            this.recorded
              ? html`<p class="note">
                  Recorded outputs include opened requests, reviews, published
                  files and outcomes, regardless of the account definition.
                </p>`
              : read.coverage.unavailable
                ? html`<p class="note">
                    Only available sources are included. Ask an account manager
                    to check access.
                  </p>`
                : nothing
          }
          ${read.coverage.estimated_dates ? html`<p class="note">Some issue dates are estimated from the first known update while closed.</p>` : nothing}
          ${
            counts.length
              ? html`<div class="kinds meta">
                  ${counts.map(([kind, n]) => {
                    const change = priorDelta(
                      n,
                      !dropped && d.prior_counts
                        ? (d.prior_counts[kind] ?? 0)
                        : null,
                      read.range
                    );
                    return html`<span
                      >${outputWords(kind, n)}${change ? ` (${change})` : ''}</span
                    >`;
                  })}
                  ${outcomes.map(([id, n], i) => {
                    const change = priorDelta(
                      n,
                      !dropped && d.prior_outcomes
                        ? (d.prior_outcomes[id] ?? 0)
                        : null,
                      read.range
                    );
                    return html`<span
                      >Outcome ${i + 1} ·
                      ${formatCount(n)}${change ? ' (' + change + ')' : ''}</span
                    >`;
                  })}
                </div>`
              : nothing
          }
          ${
            attributed !== undefined && total > 0
              ? html`<p class="note" data-testid="output-coverage">
                  ${
                    per != null
                      ? `${formatUsd(per)} est. per output.`
                      : attributed
                        ? 'Cost per output unknown: some work has no price.'
                        : 'No output here has a cost of its own: none is linked to a priced run or session.'
                  }
                  Cost known for ${formatCount(attributed)} of
                  ${formatCount(total)} outputs.
                  ${
                    !attributed && read.details.can_view_report
                      ? html`<a href="/console/reports/delivery"
                          >Compare work and cost in Reports</a
                        >`
                      : nothing
                  }
                </p>`
              : nothing
          }
        </div>
        ${!waiting && read.series?.some((v) => v != null) ? briefingChart(read, [{ name: 'Outputs', values: read.series }], 'Outputs per ' + granularity(read.range)) : nothing}
      </div>
      <div class=${this.loading ? 'busy' : ''} aria-busy=${this.loading}>
        ${
          this.failedRead
            ? html`<p class="error" role="alert">
                This list could not load.
                <button class="link" @click=${() => this.retry()}>Retry</button>
              </p>`
            : nothing
        }
        ${
          waiting
            ? this.loading
              ? html`<p role="status">Loading outputs…</p>`
              : nothing
            : items.length
              ? html`<ul class="feed">
                  ${items.map((item) => {
                    const href = outputHref(item);
                    const words = OUTPUT_WORDS[item.kind]?.[0] ?? item.kind;
                    const subject = item.subject || words;
                    return html`<li>
                      <div class="item">
                        <span class="what"
                          >${
                            href
                              ? html`<a href=${href}>${subject}</a>`
                              : subject
                          }
                          <span class="meta"
                            >${read.details.revision == null ? words : nothing}
                            ${item.action}</span
                          >
                          ${item.flow_id && item.execution_id ? html`<a href=${'/console/flows/' + encodeURIComponent(item.flow_id)}>Flow</a>` : nothing}
                          ${item.session_id ? sessionWindow(item.session_id) : nothing}</span
                        >
                        <span class="times cost"
                          >${
                            item.estimated_cost != null
                              ? formatUsd(item.estimated_cost) + ' est.'
                              : attributed
                                ? 'Cost unknown'
                                : ''
                          }</span
                        >
                        ${timestamp(item.at)}
                      </div>
                    </li>`;
                  })}
                </ul>`
              : html`<p class="note">
                  ${read.coverage.unavailable ? 'Check source access.' : this.kind || this.recorded ? `No matching outputs ${inRange(read.range)}.` : 'Choose Recorded outputs to see other work in this period.'}
                </p>`
        }
      </div>
      <div class="bar"><span class="end">${this.navigation()}</span></div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-activity': BriefingActivity;
    'briefing-delivery': BriefingDelivery;
  }
}
