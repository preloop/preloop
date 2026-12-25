import { pageFrameStyles } from '../../styles/page-frame';
import { LitElement, css, html, nothing } from 'lit';
import { DEVICE_COVERAGE_RESOURCES } from '../../discovery-progress-api';
import { property, state } from 'lit/decorators.js';
import {
  Directory,
  DirectoryError,
  filter,
  toolsStyles,
  type ToolDirectoryList,
} from '../../components/tool-directory';
import { SectionRefused } from '../../console-read-cache';
import { type ConsoleSession, isHistoryTraversal } from '../../console-session';
import { pressConsoleLink } from '../../console-transition';
import { hasPermission } from '../../permissions';
import { formatRelativeTime, parseUTCDate } from '../../utils/date';
import { formatCount } from '../../utils/count-format';
import type {
  ConsoleColumn,
  ListAnchor,
} from '../../components/console-windowed-list';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/dropdown/dropdown.js';
import '@shoelace-style/shoelace/dist/components/menu/menu.js';
import '@shoelace-style/shoelace/dist/components/menu-item/menu-item.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

export const agentsPath = '/agents/directory';
export const connectionsPath = '/agents/connections';
export const ciPath = '/ci-identities/directory';
export const summaryPath = '/agents/discovery-summary';

export interface DeviceGaps {
  machines?: number;
  failed?: number;
  missing?: number | null;
  failed_device?: string | null;
  missing_device?: string | null;
}

/** Each gap leads to its own evidence, only with a precise device key. */
export function deviceGaps(summary?: DeviceGaps): unknown {
  const link = (fp: string | null | undefined, label: string) =>
    fp && /^[0-9a-f]{64}$/.test(fp)
      ? html`<a
          @pointerdown=${pressConsoleLink}
          href=${'/console/devices/' + fp + '?tab=evidence'}
          >${label}</a
        >`
      : label;
  return html`
    ${summary?.failed ? link(summary.failed_device, summary.failed + (summary.failed === 1 ? ' failed write' : ' failed writes')) : nothing}
    ${summary?.missing ? link(summary.missing_device, summary.missing + (summary.missing === 1 ? ' missing report' : ' missing reports')) : nothing}
  `;
}

// A refused optional section: see `SectionRefused` in the read cache.
export { SectionRefused };

/** Wrap the loader of a section the page can render without. */
export function optionalSection<T>(
  load: (signal: AbortSignal) => Promise<T>
): (signal: AbortSignal) => Promise<T> {
  return async (signal) => {
    try {
      return await load(signal);
    } catch (error) {
      if (error instanceof DirectoryError && error.status === 403)
        throw new SectionRefused('Section refused');
      throw error;
    }
  };
}

const directoryResources = (): string[] => [
  ...[agentsPath, connectionsPath, ciPath].flatMap((p) => [p, p + '.count']),
  summaryPath,
  'home',
  ...DEVICE_COVERAGE_RESOURCES,
];

export function invalidateDirectory(session: ConsoleSession): void {
  session.cache.invalidate(...directoryResources());
}

/** The same, for activity nobody here caused: reads under way finish. */
export function expireDirectory(session: ConsoleSession): void {
  session.cache.expire(...directoryResources());
}

export function when(value?: string | null): unknown {
  if (!value) return 'Never';
  const date = parseUTCDate(value);
  if (!Number.isFinite(date.getTime())) return 'Unknown';
  return html`<time
    datetime=${date.toISOString()}
    title=${date.toLocaleString()}
    >${formatRelativeTime(date.toISOString())}</time
  >`;
}

export function statusChip(value: string, label?: string): unknown {
  const title =
    label ||
    (
      {
        suspended: 'Paused',
        no_key: 'No key',
        active_now: 'Active now',
        recently_active: 'Recently active',
      } as Record<string, string>
    )[value] ||
    value.charAt(0).toUpperCase() + value.slice(1);
  if (['active', 'active_now', 'recently_active'].includes(value))
    return html`<sl-badge pill variant="success">${title}</sl-badge>`;
  if (['discovered', 'expired', 'no_key'].includes(value))
    return html`<sl-badge pill variant="warning">${title}</sl-badge>`;
  return html`<sl-badge pill variant="neutral">${title}</sl-badge>`;
}

const anchors = new WeakMap<ConsoleSession['cache'], Map<string, ListAnchor>>();

/** Keep the three inventories on the frame's pager, cache and visible row window. */
export abstract class AgentCollection<
  Row extends { id: string },
> extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @property() address = '';
  @state() protected directory?: Directory<Row>;
  @state() protected notice = '';
  protected abstract path: string;
  protected abstract defaults: Record<string, string>;
  protected filters: Record<string, string> = {};
  protected query = '';
  @state() protected filtersOpen = false;
  private timer?: number;
  private off?: () => void;
  private restoreAnchor?: ListAnchor;
  private activeAddress = '';
  private denied = false;

  static styles = [
    ...toolsStyles,
    css`
      .page {
        gap: var(--sl-spacing-small);
      }
      .page.inventory.inventory {
        --page-top-gap: 4px;
      }
      .bar {
        row-gap: var(--sl-spacing-small);
      }
      .bar sl-input {
        flex: 1 1 11rem;
        max-width: 20rem;
      }
      .bar .count {
        white-space: nowrap;
        min-width: 10rem;
        text-align: right;
      }
      .bar .count sl-skeleton {
        width: 100%;
      }
      .inventory .quick {
        display: contents;
      }
      .inventory .phone {
        display: none;
      }
      .inventory .extra {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        flex-basis: 100%;
        min-width: 0;
      }
      .inventory .help {
        flex-basis: 100%;
      }
      .inventory .bar .count {
        white-space: normal;
      }
      @media (min-width: 1200px) {
        tool-directory-list[label='Agents'] {
          --console-columns: var(
            --agent-columns,
            minmax(0, 1.6fr) minmax(7.5rem, 0.9fr) minmax(0, 1.1fr)
              minmax(0, 1.4fr) minmax(5.5rem, 0.8fr) minmax(5.5rem, 0.7fr)
              minmax(5rem, 0.7fr) minmax(6.5rem, 0.9fr) 5rem
          );
        }
        tool-directory-list[label='Connections'] {
          --console-columns: minmax(0, 1.5fr) minmax(8rem, 1fr)
            minmax(9rem, 1.35fr) minmax(9rem, 1fr) minmax(0, 1fr)
            minmax(7rem, 1fr) 5rem;
        }
      }
      @media (max-width: 767px) {
        .inventory {
          --console-narrow-sort: none;
        }
        .inventory .phone {
          display: block;
        }
        .inventory .quick:not([data-open]),
        .inventory
          .bar:has(.quick:not([data-open]))
          > :is(pin-view, column-picker) {
          display: none;
        }
        .inventory .bar > sl-input {
          max-width: none;
          width: auto;
          flex: 1 1 55%;
        }
        .inventory .bar > sl-button {
          flex: 0 0 auto;
        }
        .inventory .bar .count {
          order: 1;
          flex-basis: 100%;
        }
        .inventory .quick sl-select,
        .inventory .extra sl-select {
          width: auto;
          flex: 1 1 9rem;
        }
        .inventory .quick sl-select.phone,
        .inventory .extra .phone {
          flex-basis: 100%;
        }
      }
      .notice {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        background: color-mix(
          in srgb,
          var(--sl-color-warning-500) 10%,
          transparent
        );
        border: 1px solid
          color-mix(in srgb, var(--sl-color-warning-500) 32%, transparent);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
      }
      .notice.placeholder {
        min-height: var(--target);
        background: transparent;
        border-color: transparent;
      }
      .notice.placeholder sl-skeleton {
        width: 100%;
      }
      .notice span {
        flex: 1 1 12rem;
      }
      .notice a {
        display: inline-flex;
        align-items: center;
        min-height: var(--target);
        min-width: var(--target);
      }
      .secondary {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        align-items: center;
      }
      .secondary effective-access-preview[open] {
        width: 100%;
      }
      .secondary small {
        flex: 1 1 14rem;
      }
      .secondary sl-input {
        min-width: 0;
      }
      .danger {
        margin-inline-start: var(--sl-spacing-large);
      }
      view-header {
        margin-bottom: var(--sl-spacing-x-small);
      }
      @media (max-width: 767px) {
        .bar sl-input {
          flex: 1 1 45%;
          min-width: 0;
        }
        .bar sl-select {
          flex: 1 1 37%;
        }
        .bar .count {
          margin: 0;
          text-align: left;
          min-width: 7rem;
        }
        .bar sl-button {
          flex: 1;
        }
        .actions {
          justify-content: flex-start;
        }
        .secondary small {
          display: none;
        }
      }
    `,
    pageFrameStyles,
  ];

  protected can(name: string): boolean {
    return hasPermission(this.session.permissions, name);
  }
  protected get readable(): boolean {
    return true;
  }
  protected get live(): boolean {
    return (
      !this.denied &&
      this.isConnected &&
      !!this.session?.enabled &&
      !this.session.cache.disposed
    );
  }

  protected willUpdate(changes: Map<PropertyKey, unknown>): void {
    const newScope =
      !this.off ||
      (changes.has('session') &&
        (changes.get('session') as ConsoleSession | undefined)?.cache !==
          this.session.cache);
    if (newScope) {
      this.denied = false;
      this.filtersOpen = false;
      clearTimeout(this.timer);
      this.off?.();
      this.resetDraft();
      this.off = this.session.cache.onDispose(() => {
        clearTimeout(this.timer);
        this.directory?.pager.disconnect();
        this.directory = undefined;
        this.notice = '';
        this.resetDraft();
        this.requestUpdate();
      });
      if (this.live) this.startScope();
    }
    if (!this.readable) {
      this.directory?.pager.disconnect();
      this.directory = undefined;
      return;
    }
    if (this.live && (!this.directory || changes.has('address') || newScope)) {
      this.activeAddress = this.address || location.href;
      const params = new URL(this.activeAddress, location.origin).searchParams;
      let next = { ...this.defaults };
      for (const name in next)
        next[name] =
          params.get(
            name === 'query'
              ? 'q'
              : name === 'kind' && this.path === agentsPath
                ? 'kinds'
                : name
          ) ?? next[name];
      // Historical bookmarks identify one exact connection, in any state.
      if (
        this.path === connectionsPath &&
        next.identify &&
        !params.has('state')
      )
        next.state = 'all';
      next = this.permit(next);
      this.query = next.query;
      if (isHistoryTraversal())
        this.restoreAnchor = anchors
          .get(this.session.cache)
          ?.get(this.activeAddress);
      if (
        !this.directory ||
        newScope ||
        JSON.stringify(next) !== JSON.stringify(this.filters)
      )
        this.read(next);
    }
  }
  /** Drop a linked choice this reader cannot have. */
  protected permit(next: Record<string, string>): Record<string, string> {
    return next;
  }
  protected resetDraft(): void {}
  protected startScope(): void {}
  protected updated(): void {
    const list = this.list();
    if (this.restoreAnchor && this.directory?.pager.ready && list) {
      void list.restore(this.restoreAnchor);
      this.restoreAnchor = undefined;
    }
  }
  private list(): ToolDirectoryList | null {
    return this.renderRoot.querySelector<ToolDirectoryList>(
      'tool-directory-list'
    );
  }
  protected remember = (): void => {
    const anchor = this.list()?.anchor();
    if (!anchor || !this.live) return;
    const saved = anchors.get(this.session.cache) ?? new Map();
    if (saved.size >= 16) saved.delete(saved.keys().next().value);
    saved.set(this.activeAddress, anchor);
    anchors.set(this.session.cache, saved);
  };
  connectedCallback(): void {
    super.connectedCallback();
    this.addEventListener('click', this.remember, true);
    if (this.hasUpdated) this.requestUpdate();
  }
  disconnectedCallback(): void {
    this.removeEventListener('click', this.remember, true);
    this.off?.();
    this.off = undefined;
    clearTimeout(this.timer);
    this.directory?.pager.disconnect();
    this.directory = undefined;
    this.resetDraft();
    super.disconnectedCallback();
  }
  private read(next: Record<string, string>): void {
    this.filters = next;
    this.directory?.pager.disconnect();
    const source = new Directory<Row>(
      this,
      this.session,
      this.path,
      next,
      () => {
        if (this.directory !== source || !this.live) return;
        this.denied = true;
        invalidateDirectory(this.session);
        source.pager.disconnect();
        this.directory = undefined;
        this.resetDraft();
        this.requestUpdate();
      }
    );
    this.directory = source;
  }
  protected change = (name: string, value: string): void => {
    if (!this.live) return;
    clearTimeout(this.timer);
    const next = name
      ? { ...this.filters, query: this.query, [name]: value }
      : { ...this.defaults };
    this.query = next.query;
    const url = new URL(location.href);
    for (const key in next) {
      const param =
        key === 'query'
          ? 'q'
          : key === 'kind' && this.path === agentsPath
            ? 'kinds'
            : key;
      if (
        next[key] &&
        (next[key] !== this.defaults[key] ||
          (key === 'state' && next.identify && this.path === connectionsPath))
      )
        url.searchParams.set(param, next[key]);
      else url.searchParams.delete(param);
    }
    this.activeAddress = url.href;
    history.replaceState(history.state, '', url);
    this.read(next);
  };
  protected clear = (): void => this.change('', '');
  protected get filtered(): boolean {
    return Object.keys(this.defaults).some(
      (k) =>
        k !== 'sort' && k !== 'group' && this.filters[k] !== this.defaults[k]
    );
  }
  protected empty(message: unknown): unknown {
    return this.filtered
      ? html`No matches.
          <sl-button size="small" @click=${this.clear}
            >Clear filters</sl-button
          >`
      : message;
  }
  protected search(label: string): unknown {
    return html`<sl-input
      clearable
      size="small"
      maxlength="256"
      placeholder=${label}
      aria-label=${label}
      .value=${this.query}
      @sl-input=${(e: Event) => {
        this.query = (e.target as HTMLInputElement).value;
        clearTimeout(this.timer);
        this.timer = window.setTimeout(
          () => this.change('query', this.query),
          180
        );
      }}
      ><sl-icon slot="prefix" name="search"></sl-icon
    ></sl-input>`;
  }
  protected pick(field: string, label: string, choices: string[][]): unknown {
    return filter(label, this.filters[field], choices, (v) =>
      this.change(field, v)
    );
  }
  protected seen(label: string): unknown {
    return this.pick('seen', label, [
      ['last_10_minutes', 'Last 10 minutes'],
      ['last_1_hour', 'Last hour'],
      ['last_24_hours', 'Last day'],
      ['last_7_days', 'Last 7 days'],
      ...(this.path === connectionsPath ? [['never', 'Never used']] : []),
    ]);
  }
  protected filterButton(count: number, phoneOnly = false): unknown {
    return html`<sl-button
      class=${phoneOnly ? 'phone' : ''}
      size="small"
      aria-expanded=${String(this.filtersOpen)}
      @click=${() => (this.filtersOpen = !this.filtersOpen)}
      >Filters ${count || ''}</sl-button
    >`;
  }
  protected phoneSort(columns: ConsoleColumn[]): unknown {
    return html`<sl-select
      class="phone"
      aria-label="Sort by"
      size="small"
      .value=${this.filters.sort}
      @sl-change=${(event: Event) => this.sort((event.target as HTMLSelectElement).value)}
    >
      ${columns.map(({ label, sort }) =>
        sort
          ? html`<sl-option value=${sort}>${label} ascending</sl-option>
              <sl-option value=${'-' + sort}>${label} descending</sl-option>`
          : nothing
      )}
    </sl-select>`;
  }
  /** What the total is made of, where a page counts more than one set. */
  protected includes(): string {
    return '';
  }
  /** Matched of total, the noun agreeing with the total ("1 of 1 agent"). */
  protected count(label: string, one: string): unknown {
    const counts = this.directory?.totals;
    return html`${this.filtered ? html`<sl-button size="small" variant="text" @click=${this.clear}>Clear filters</sl-button>` : nothing}
      <span class="count" data-skeleton-count aria-live="polite"
        >${counts ? (counts.total ? `${formatCount(counts.matched)} of ${formatCount(counts.total)} ${counts.total === 1 ? one : label}${this.includes()}` : nothing) : html`<sl-skeleton effect="none"></sl-skeleton>`}</span
      >`;
  }
  protected sort = (v: string): void => this.change('sort', v);
  public refresh(): void {
    if (!this.live) return;
    invalidateDirectory(this.session);
    void this.directory?.pager.refresh();
  }
  /**
   * Live activity: re-read the rows shown, never the read under way.
   *
   * @param totals Also renew the count.
   */
  public async revalidate(totals = true): Promise<void> {
    if (!this.live) return;
    expireDirectory(this.session);
    await this.directory?.pager.revalidate(totals);
  }
  protected get unavailable(): unknown {
    return html`<p role="alert">
      Access changed. Return to <a href="/console">Home</a> to refresh your
      access.
    </p>`;
  }
}
