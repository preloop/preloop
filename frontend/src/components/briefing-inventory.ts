import { pinControl } from './pin-view';
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { keyed } from 'lit/directives/keyed.js';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import {
  readSection,
  type BriefingRange,
  type BriefingSection,
  type InventoryDetails,
  type InventoryRow,
  type InventoryTab,
  INVENTORY_TABS,
} from '../console-briefing-api';
import { readStatus } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  RANGE_LABEL,
  rollingRange,
  statusWord,
  TAB_WORDS,
  sentenceCase,
} from '../utils/briefing-format';
import { formatCount } from '../utils/count-format';
import { costLabel } from '../utils/cost-label';
import { formatUsd, formatUsdExact } from '../utils/money';
import { relativeTime } from '../utils/relative-time';
import { briefingBodyStyles } from './briefing-trend';
import { visibleRows } from './briefing-work';

type CountsRead = BriefingSection<InventoryDetails>;
type PageRead = BriefingSection<InventoryDetails, InventoryRow>;

const INVENTORY_COUNT_LABELS: Partial<Record<InventoryTab, string>> = {
  agents: 'Managed agents',
  flows: 'Flows',
  models: 'Models',
  tools: 'Tools',
  devices: 'Devices',
};

/** All known machines, and how many of them are heard of. */
function reportedText(details: InventoryDetails): string {
  const n = details.counts?.devices;
  const reported = details.reported;
  return n && reported
    ? `All known machines. ${formatCount(Math.min(reported.machines, n))} of ${formatCount(n)} reported in the last ${reported.days} days.`
    : '';
}

/** What a count includes, where another page counts a wider set. */
const INVENTORY_INCLUDES: Partial<Record<InventoryTab, string>> = {
  agents:
    'Onboarded agents. Discovered agents and all-time usage are on the Agents page.',
  tools: 'Tools of your servers. Built-in and native tools are not counted.',
};

export const TAB_PATH: Record<InventoryTab, string> = {
  agents: '/console/agents',
  flows: '/console/flows',
  models: '/console/models',
  tools: '/console/tools',
  people: '/console/people',
  devices: '/console/devices',
};

export const SORT_WORDS: Record<string, string> = {
  'last-active': 'Last active',
  'last-run': 'Last run',
  'last-login': 'Last login',
  'last-seen': 'Last seen',
  requests: 'Requests',
  spend: 'Spend',
  runs: 'Runs',
  failures: 'Failures',
  calls: 'Calls',
  agents: 'Agents',
  name: 'Name',
};

interface Column {
  label: string;
  value: (row: InventoryRow) => unknown;
  numeric?: boolean;
}

const time = (key: string) => (row: InventoryRow) =>
  row[key]
    ? html`<time
        datetime=${row[key]}
        title=${new Date(String(row[key])).toLocaleString()}
        >${relativeTime(String(row[key]))}</time
      >`
    : '—';
const count = (key: string) => (row: InventoryRow) =>
  row[key] == null ? '—' : formatCount(Number(row[key]));
/** The same words as the Agents page. */
const spend = (row: InventoryRow) => {
  const covered = Number(row.covered ?? 0);
  const { text, title } = costLabel({
    amount: row.spend == null ? null : Number(row.spend),
    requests: Number(row.requests ?? 0),
    unpriced: Number(row.unpriced ?? 0),
    covered: covered ? { request_count: covered } : null,
  });
  return html`<span title=${title}>${text}</span>`;
};
const text = (key: string) => (row: InventoryRow) =>
  row[key] == null || row[key] === '' ? '—' : statusWord(String(row[key]));

/** Columns in the spec's priority order; the first is always the name. */
export const COLUMNS: Record<InventoryTab, Column[]> = {
  agents: [
    { label: 'State', value: text('state') },
    { label: 'Last seen', value: time('last_active') },
    { label: 'Model', value: (r) => r.model ?? '—' },
    { label: 'Requests', value: count('requests'), numeric: true },
    { label: 'Tokens', value: count('tokens'), numeric: true },
    { label: 'Est. cost', value: spend, numeric: true },
  ],
  flows: [
    {
      label: 'Last run',
      value: (r) =>
        r.last_run
          ? html`${statusWord(String(r.status ?? ''))}
            ${r.subject ? html`· ${r.subject}` : nothing} ·
            ${relativeTime(String(r.last_run))}`
          : // Another person's flow is listed by name only.
            r.runs == null
            ? '—'
            : 'No runs',
    },
    { label: 'Runs', value: count('runs'), numeric: true },
    { label: 'Failed', value: count('failures'), numeric: true },
    { label: 'Tokens', value: count('tokens'), numeric: true },
    {
      label: 'Est. cost',
      value: (r) => (r.runs == null ? '—' : spend(r)),
      numeric: true,
    },
  ],
  models: [
    { label: 'Provider', value: (r) => r.provider ?? '—' },
    { label: 'Requests', value: count('requests'), numeric: true },
    { label: 'Tokens', value: count('tokens'), numeric: true },
    { label: 'Est. cost', value: spend, numeric: true },
  ],
  tools: [
    { label: 'Server', value: (r) => r.server ?? '—' },
    { label: 'Calls', value: count('calls'), numeric: true },
    { label: 'Failed', value: count('failures'), numeric: true },
  ],
  people: [
    { label: 'Role', value: (r) => r.role ?? '—' },
    { label: 'Last login', value: time('last_login') },
    { label: 'Agents', value: count('agents'), numeric: true },
    { label: 'Tokens', value: count('tokens'), numeric: true },
    { label: 'Est. cost', value: spend, numeric: true },
  ],
  devices: [
    { label: 'Runner', value: text('runner') },
    {
      label: 'Last seen',
      value: (r) => (r.last_seen ? time('last_seen')(r) : 'No report'),
    },
    { label: 'People', value: count('people'), numeric: true },
    { label: 'Agents', value: count('agents'), numeric: true },
  ],
};

/** A row opens its own page where one exists, else the list. */
export function rowHref(tab: InventoryTab, row: InventoryRow): string {
  const id = encodeURIComponent(row.id);
  if (tab === 'agents') return `/console/agents/${id}`;
  if (tab === 'flows') return `/console/flows/${id}`;
  if (tab === 'models' && !id.startsWith('alias-'))
    return '/console/models/' + id;
  if (tab === 'tools' && row.name)
    return '/console/tools#tool=' + encodeURIComponent(row.name);
  if (tab === 'people') return '/console/people/' + id;
  return TAB_PATH[tab];
}

/** View all keeps the same sort and range. */
export function viewAllHref(
  tab: InventoryTab,
  sort: string | undefined,
  direction: string | undefined,
  range: BriefingRange
): string {
  const params = new URLSearchParams();
  if (sort) params.set('sort', sort);
  if (direction) params.set('direction', direction);
  params.set('range', rollingRange(range));
  return `${TAB_PATH[tab]}?${params}`;
}

const SETUP: Partial<Record<InventoryTab, string>> = {
  agents: 'agent.onboard',
  flows: 'flow.create',
  models: 'model.create',
  tools: 'server.connect',
  people: 'person.invite',
};

interface SetupAction {
  id: string;
  label: string;
}

interface Saved {
  tab?: InventoryTab;
  sort?: Partial<Record<InventoryTab, string>>;
  directions?: Partial<Record<InventoryTab, 'asc' | 'desc'>>;
}

function savedKey(): string {
  const scope = currentConsoleSession()?.cache.scope;
  return `preloop.console.briefing.inventory:${scope?.effectivePerson ?? ''}:${scope?.account ?? ''}:${scope?.scope ?? ''}`;
}

function readSaved(): Saved {
  try {
    const raw = JSON.parse(localStorage.getItem(savedKey()) ?? '{}');
    return raw && typeof raw === 'object' ? raw : {};
  } catch {
    return {};
  }
}

/**
 * The tab to open: the remembered one while it is still allowed and has
 * rows, else the first allowed populated tab in fixed order.
 */
export function chooseTab(
  details: InventoryDetails,
  remembered: InventoryTab | undefined
): InventoryTab | null {
  const counts = details.counts ?? {};
  if (remembered && INVENTORY_TABS.includes(remembered) && counts[remembered])
    return remembered;
  return (
    (details.first && counts[details.first] ? details.first : null) ??
    INVENTORY_TABS.find((tab) => counts[tab]) ??
    INVENTORY_TABS.find((tab) => tab in counts) ??
    null
  );
}

/**
 * Inventory, expanded: counted tabs (Agents, Flows, Models, Tools, People
 * and Devices when permitted), a sort per tab, a bounded page of rows and
 * View all with the same sort and range. Counts are independent of the
 * rows; a missing tab is not permitted and a null count is unavailable.
 */
@customElement('briefing-inventory')
export class BriefingInventory extends LitElement {
  @property({ attribute: false }) data?: CountsRead;
  @property({ type: String }) range: BriefingRange = '30d';
  @property({ attribute: false }) selection?: Record<string, string>;
  /** A restored, offscreen panel only needs its counts until approached. */
  @property({ type: Boolean, attribute: 'defer-rows' }) deferRows = false;
  private observer?: IntersectionObserver;
  private pinnedTab?: InventoryTab;
  @state() private unavailable = false;
  @state() private tab: InventoryTab | null = null;
  @state() private sorts: Partial<Record<InventoryTab, string>> = {};
  @state() private page?: PageRead;
  @state() private loading = false;
  @state() private failedRead = false;
  private abort?: AbortController;
  @state() private cap = visibleRows(window.innerWidth);
  private onResize = (): void => {
    this.cap = visibleRows(window.innerWidth);
  };
  @state() private directions: Partial<Record<InventoryTab, 'asc' | 'desc'>> =
    {};
  private get direction(): 'asc' | 'desc' {
    return this.tab && this.directions[this.tab] === 'asc'
      ? 'asc'
      : this.tab && this.directions[this.tab] === 'desc'
        ? 'desc'
        : this.sort === 'name'
          ? 'asc'
          : 'desc';
  }
  private sortBy(sort: string): void {
    if (!this.tab) return;
    this.directions = {
      ...this.directions,
      [this.tab]:
        sort === this.sort
          ? this.direction === 'asc'
            ? 'desc'
            : 'asc'
          : sort === 'name'
            ? 'asc'
            : 'desc',
    };
    this.sorts = { ...this.sorts, [this.tab]: sort };
    this.page = undefined;
    this.save();
    void this.load();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    css`
      [role='tablist'] {
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
      }
      [role='tab'] {
        font: inherit;
        color: var(--console-meta-color);
        background: none;
        border: 0;
        border-bottom: 2px solid transparent;
        margin-bottom: -1px;
        padding: var(--sl-spacing-x-small) 0;
        cursor: pointer;
        min-height: 2.25rem;
      }
      [role='tab'][aria-selected='true'] {
        color: var(--sl-color-neutral-1000);
        border-bottom-color: var(--sl-color-primary-600);
      }
      [role='tab'] .n {
        font-variant-numeric: tabular-nums;
        margin-inline-start: 4px;
      }
      .bar {
        margin-top: var(--sl-spacing-small);
      }
      .table {
        max-width: 76rem;
        margin-block-start: var(--sl-spacing-small);
        container-type: inline-size;
      }
      table {
        width: 100%;
        table-layout: fixed;
        border-collapse: collapse;
        font-size: var(--console-text-body);
      }
      th,
      td {
        text-align: start;
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        overflow-wrap: anywhere;
      }
      tr {
        height: 2.75rem;
      }
      th button {
        text-align: inherit;
      }
      td:first-child a {
        font-weight: 500;
      }
      th {
        font-weight: 500;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        border-top: 0;
      }
      th:first-child,
      td:first-child {
        padding-inline-start: 0;
        white-space: normal;
        overflow-wrap: anywhere;
        width: 26%;
      }
      td.n,
      th.n {
        text-align: end;
        font-variant-numeric: tabular-nums;
      }
      th button {
        font: inherit;
        background: none;
        color: inherit;
        padding: 0;
        border: none;
        cursor: pointer;
      }
      th button:hover {
        text-decoration: underline;
      }
      .details {
        display: none;
      }
      summary {
        color: var(--console-link-color);
        cursor: pointer;
      }
      .data {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }
      .data span {
        color: var(--console-meta-color);
      }
      @container (max-width:50rem) {
        tr > :nth-child(n + 4) {
          display: none;
        }
        .details {
          display: block;
        }
        td:first-child,
        th:first-child {
          width: 40%;
        }
        td {
          vertical-align: top;
        }
      }
      @container (max-width:42rem) {
        thead {
          display: none;
        }
        table,
        tbody,
        tr {
          display: block;
        }
        tbody tr {
          display: grid;
          grid-template-columns: minmax(0, 1fr) minmax(0, 40%);
          border-top: 1px solid var(--console-hairline);
          padding-block: var(--sl-spacing-small);
        }
        tbody td,
        tbody td:first-child {
          border: none;
          width: auto;
          padding: 0;
        }
        td:nth-child(2) {
          text-align: right;
        }
        td:nth-child(3) {
          grid-column: 1/-1;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
          text-align: left;
        }
        td:nth-child(2)::before,
        td:nth-child(3)::before {
          content: attr(data-label) ' ';
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        [role='tab'],
        summary,
        th button {
          min-height: 44px;
          min-width: 44px;
        }
        summary {
          line-height: 44px;
        }
      }
      .placeholder {
        height: 2.75rem;
        border-top: 1px solid var(--console-hairline);
        box-sizing: border-box;
      }
      .placeholder::before {
        content: '';
        display: block;
        width: 25%;
        border-bottom: 0.5rem solid var(--sl-color-neutral-200);
        padding-top: 1rem;
      }
      .loading-label {
        display: flex;
        align-items: center;
        height: 2.75rem;
      }
      @container (max-width:42rem) {
        .placeholder {
          height: 7rem;
        }
        .loading-label {
          height: auto;
        }
        tr {
          height: auto;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    const saved = readSaved();
    this.sorts = saved.sort ?? {};
    this.directions = saved.directions ?? {};
    this.remembered = saved.tab;
    if (this.selection) {
      const { tab, sort, direction } = this.selection;
      this.pinnedTab = INVENTORY_TABS.find((t) => t === tab);
      this.sorts = { ...this.sorts, [tab]: sort };
      this.directions = { ...this.directions, [tab]: direction };
    }
    window.addEventListener('resize', this.onResize);
    if (this.hasUpdated) this.requestUpdate('data');
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener('resize', this.onResize);
    this.observer?.disconnect();
    this.observer = undefined;
    this.abort?.abort();
  }

  private remembered?: InventoryTab;
  private setup?: SetupAction;

  /** The shell supplies permitted actions and rechecks access on launch. */
  private readSetup(): void {
    this.setup = undefined;
    const tab = this.tab;
    if (!tab) return;
    const count = this.data?.details.counts?.[tab];
    const id = SETUP[tab];
    if (!id || !(count === 0 || (tab === 'people' && count === 1))) return;
    this.dispatchEvent(
      new CustomEvent('console-lane-add', {
        bubbles: true,
        composed: true,
        detail: {
          ids: [id],
          respond: (actions: SetupAction[]) => {
            this.setup = actions.find((action) => action.id === id);
          },
        },
      })
    );
  }

  private launchSetup(): void {
    if (!this.setup) return;
    this.dispatchEvent(
      new CustomEvent('console-launch', {
        bubbles: true,
        composed: true,
        detail: { id: this.setup.id },
      })
    );
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    if (
      (changed.has('data') || changed.has('range') || changed.has('cap')) &&
      this.data
    ) {
      const tab =
        this.pinnedTab ??
        chooseTab(this.data.details, this.tab ?? this.remembered);
      const details = this.data.details;
      this.unavailable =
        !!this.pinnedTab &&
        (!(this.pinnedTab in (details.counts ?? {})) ||
          !details.sorts?.[this.pinnedTab]?.includes(
            this.sorts[this.pinnedTab] ?? ''
          ));
      if (this.unavailable) {
        this.abort?.abort();
        this.page = undefined;
        this.tab = null;
        return;
      }
      const moved = tab !== this.tab;
      this.tab = tab;
      if (moved || changed.has('range')) this.page = undefined;
      if (this.isConnected) this.loadWhenVisible();
    }
    if (changed.has('data') || changed.has('tab')) this.readSetup();
  }

  private loadWhenVisible(): void {
    // Explicit opens and pins load immediately. Once the list has been
    // requested, keep the existing refresh and cancellation behavior.
    if (
      !this.deferRows ||
      this.selection ||
      this.abort ||
      typeof IntersectionObserver === 'undefined'
    ) {
      void this.load();
      return;
    }
    if (this.observer) return;
    this.observer = new IntersectionObserver(
      (entries, observer) => {
        if (
          this.observer === observer &&
          entries.some((entry) => entry.isIntersecting)
        )
          void this.load();
      },
      { rootMargin: '180px 0px' }
    );
    this.observer.observe(this);
  }

  private save(): void {
    try {
      localStorage.setItem(
        savedKey(),
        JSON.stringify({
          tab: this.tab,
          sort: this.sorts,
          directions: this.directions,
        })
      );
    } catch {
      /* The choice still applies for this visit. */
    }
  }

  private get sort(): string | undefined {
    const tab = this.tab;
    if (!tab) return undefined;
    const allowed = this.data?.details.sorts?.[tab] ?? [];
    const chosen = this.sorts[tab];
    return chosen && allowed.includes(chosen) ? chosen : allowed[0];
  }

  private async load(): Promise<void> {
    this.observer?.disconnect();
    this.observer = undefined;
    const tab = this.tab;
    const previous = this.abort;
    this.failedRead = false;
    this.loading = false;
    if (!tab || !this.data?.details.counts?.[tab]) {
      previous?.abort();
      this.page = undefined;
      return;
    }
    const abort = (this.abort = new AbortController());
    const sort = this.sort;
    const filters = {
      tab,
      ...(sort ? { sort } : {}),
      direction: this.direction,
      limit: this.cap,
    };
    this.loading = true;
    this.failedRead = false;
    const { hit, refresh } = readSection<PageRead>(
      currentConsoleSession()?.cache,
      'inventory/page',
      this.range,
      filters,
      abort.signal
    );
    // Subscribe before releasing the old observer. A parent refresh can
    // request the same page while its first fetch is still in flight.
    previous?.abort();
    this.page = hit ?? this.page;
    try {
      const page = await refresh;
      if (!abort.signal.aborted) {
        if (page.details.tab !== tab) throw new Error('Inventory tab changed');
        this.page = page;
      }
    } catch (error) {
      if (!abort.signal.aborted) {
        this.failedRead = true;
        if ([401, 403, 409, 422].includes(readStatus(error) ?? 0)) {
          this.page = undefined;
          currentConsoleSession()?.cache.invalidate(
            'console.briefing.inventory/page'
          );
        }
      }
    } finally {
      if (!abort.signal.aborted) this.loading = false;
    }
  }

  private select(tab: InventoryTab, focus = false): void {
    if (tab === this.tab) return;
    this.pinnedTab = undefined;
    this.tab = tab;
    this.page = undefined;
    this.save();
    void this.load();
    if (focus)
      void this.updateComplete.then(() =>
        this.renderRoot
          .querySelector<HTMLElement>(`[role='tab'][data-tab='${tab}']`)
          ?.focus()
      );
  }

  private onKey(event: KeyboardEvent, tabs: InventoryTab[]): void {
    const index = tabs.indexOf(this.tab as InventoryTab);
    const next =
      event.key === 'ArrowRight'
        ? tabs[(index + 1) % tabs.length]
        : event.key === 'ArrowLeft'
          ? tabs[(index - 1 + tabs.length) % tabs.length]
          : event.key === 'Home'
            ? tabs[0]
            : event.key === 'End'
              ? tabs[tabs.length - 1]
              : null;
    if (!next) return;
    event.preventDefault();
    this.select(next, true);
  }

  render() {
    const data = this.data;
    if (!data) return nothing;
    if (this.unavailable)
      return html`<p role="status">
        This inventory view is no longer available.
      </p>`;
    const counts = data.details.counts ?? {};
    const tabs = INVENTORY_TABS.filter((tab) => tab in counts);
    const tab = this.tab;
    const sorts = tab ? (data.details.sorts?.[tab] ?? []) : [];
    const page = this.page && this.page.details.tab === tab ? this.page : null;
    const includes =
      tab === 'devices'
        ? reportedText(data.details)
        : tab && INVENTORY_INCLUDES[tab];
    return html`<div
        role="tablist"
        aria-label="Inventory"
        @keydown=${(e: KeyboardEvent) => this.onKey(e, tabs)}
      >
        ${tabs.map(
          (t) =>
            html`<button
              role="tab"
              data-tab=${t}
              id=${'tab-' + t}
              aria-selected=${t === tab ? 'true' : 'false'}
              aria-controls="inventory-panel"
              tabindex=${t === tab ? '0' : '-1'}
              @click=${() => this.select(t)}
            >
              ${INVENTORY_COUNT_LABELS[t] ?? TAB_WORDS[t][2]}<span class="n"
                >${counts[t] == null ? '·' : formatCount(counts[t])}</span
              >
            </button>`
        )}
      </div>
      ${
        tab
          ? html`<div
              id="inventory-panel"
              role="tabpanel"
              aria-labelledby=${'tab-' + tab}
            >
              <div class="bar">
                ${
                  sorts.length > 1 && !!counts[tab]
                    ? keyed(
                        sorts.join(','),
                        html`<select
                          aria-label="Sort"
                          .value=${this.sort ?? ''}
                          @change=${(e: Event) => this.sortBy((e.target as HTMLSelectElement).value)}
                        >
                          ${sorts.map(
                            (s) =>
                              html`<option
                                value=${s}
                                ?selected=${s === this.sort}
                              >
                                ${SORT_WORDS[s] ?? s}
                              </option>`
                          )}
                        </select>`
                      )
                    : nothing
                }
                ${this.sort ? pinControl('objects', { tab, sort: this.sort, direction: this.direction, range: this.range }) : nothing}
                ${this.sort && !!counts[tab] ? html`<button class="quiet" aria-label="Reverse sort direction" @click=${() => this.sortBy(this.sort!)}>${this.direction === 'desc' ? 'Descending' : 'Ascending'}</button>` : nothing}
                <span class="meta" role="status"
                  >${RANGE_LABEL[this.range]}${page && counts[tab] != null ? ' · ' + page.items.length + ' of ' + counts[tab]!.toLocaleString() : ''}</span
                >
                ${includes ? html`<span class="meta" data-includes>${includes}</span>` : nothing}
                ${
                  counts[tab] == null
                    ? html`<span class="meta">Count unavailable</span>`
                    : nothing
                }
                <span class="end">
                  ${this.setup ? html`<button class="link" data-setup @click=${this.launchSetup}>${this.setup.label}</button>` : nothing}
                  <a
                    href=${viewAllHref(
                      tab,
                      page?.details.sort ?? this.sort,
                      page?.details.direction ?? this.direction,
                      this.range
                    )}
                    >View all ${TAB_WORDS[tab][1]}</a
                  >
                </span>
              </div>
              ${counts[tab] === 0 ? html`<p class="note">No ${TAB_WORDS[tab][1]} yet.</p>` : counts[tab] == null ? html`<button class="link" @click=${() => this.dispatchEvent(new CustomEvent('retry-counts'))}>Retry counts</button>` : this.table(tab, page)}
            </div>`
          : html`<p class="note">Open a list to see who uses what.</p>`
      }`;
  }

  private cell(column: Column, row: InventoryRow) {
    const value = column.value(row);
    if (column.label === 'Last run' && row.execution_id)
      return html`<a
        href=${'/console/runs/' + encodeURIComponent(String(row.execution_id))}
        >${value}</a
      >`;
    if (column.label === 'Runs' && row.runs != null)
      return html`<a
        href=${'/console/runs?' + new URLSearchParams({ flow_id: row.id, range: rollingRange(this.range) })}
        >${value}</a
      >`;
    return value;
  }

  private table(tab: InventoryTab, page: PageRead | null) {
    const message = this.failedRead
      ? html`<p class="error" role="alert">
          These rows could not load.
          <button class="link" @click=${() => void this.load()}>Retry</button>
        </p>`
      : nothing;
    if (!page)
      return this.failedRead
        ? message
        : html`<div class="table" aria-busy="true">
            <div class="loading-label meta" role="status">
              Loading ${TAB_WORDS[tab][1]}…
            </div>
            ${Array.from({ length: Math.min(this.cap, this.data?.details.counts?.[tab] ?? this.cap) }, () => html`<div class="placeholder"></div>`)}
          </div>`;
    if (!page.items.length)
      return html`<p class="note">No ${TAB_WORDS[tab][1]} yet.</p>`;
    const columns = COLUMNS[tab];
    const options = this.data?.details.sorts?.[tab] ?? [];
    const heading = (label: string, numeric = false) => {
      const key: Record<string, string> = {
        'Last seen': tab === 'agents' ? 'last-active' : 'last-seen',
        'Last run': 'last-run',
        'Last login': 'last-login',
        'Est. cost': 'spend',
        Failed: 'failures',
      };
      const sort =
        label === sentenceCase(TAB_WORDS[tab][0])
          ? 'name'
          : (key[label] ?? label.toLowerCase());
      const active = this.sort === sort;
      return html`<th
        scope="col"
        class=${numeric ? 'n' : ''}
        aria-sort=${active ? (this.direction === 'asc' ? 'ascending' : 'descending') : nothing}
      >
        ${options.includes(sort) ? html`<button @click=${() => this.sortBy(sort)}>${label}${active ? (this.direction === 'asc' ? ' ↑' : ' ↓') : ''}</button>` : label}
      </th>`;
    };
    return html`${message}
      <div class="table ${this.loading ? 'busy' : ''}">
        <table aria-label=${TAB_WORDS[tab][2]}>
          <thead>
            <tr>
              ${heading(sentenceCase(TAB_WORDS[tab][0]))}
              ${columns.map((c) => heading(c.label, c.numeric))}
            </tr>
          </thead>
          <tbody>
            ${repeat(
              page.items.slice(0, this.cap),
              (r) => r.id,
              (row) =>
                html`<tr>
                  <td>
                    <a href=${rowHref(tab, row)}>${row.name ?? 'Unnamed'}</a>
                  </td>
                  ${columns.map(
                    (c, index) =>
                      html`<td
                        class=${c.numeric ? 'n' : ''}
                        data-label=${c.label}
                      >
                        ${this.cell(c, row)}
                        ${
                          index === 1
                            ? html`<details class="details">
                                <summary>Details</summary>
                                <div class="data">
                                  ${columns.slice(2).map((detail) => html`<div><span>${detail.label}</span> ${detail.value(row)}</div>`)}
                                </div>
                              </details>`
                            : nothing
                        }
                      </td>`
                  )}
                </tr>`
            )}
          </tbody>
        </table>
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-inventory': BriefingInventory;
  }
}
