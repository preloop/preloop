import { css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import { ApiError, fetchWithAuth } from '../../../api';
import { REST_API_PREFIX } from '../../../api-path';
import {
  currentConsoleSession,
  isHistoryTraversal,
} from '../../../console-session';
import {
  ConsoleWindowedList,
  type ListAnchor,
} from '../../../components/console-windowed-list';
import { ConsolePager, type ConsoleCount } from '../../../console-paging';
import { type ConsoleReadCache } from '../../../console-read-cache';
import { formatRelativeTime } from '../../../utils/date';

const anchors = new WeakMap<ConsoleReadCache, Map<string, ListAnchor>>();

/** Compound rows keep the shared scroller, keyboard paging and focus pinning. */
@customElement('settings-window')
export class SettingsWindow extends ConsoleWindowedList {
  @property({ type: Boolean }) remember = false;
  private scope?: ConsoleReadCache;
  private returning = false;

  connectedCallback(): void {
    super.connectedCallback();
    this.scope = currentConsoleSession()?.cache;
    this.returning = isHistoryTraversal();
  }

  protected updated(): void {
    super.updated();
    if (this.loading || !this.returning || !this.remember) return;
    this.returning = false;
    const saved = this.scope && anchors.get(this.scope)?.get(this.label);
    if (saved && this.rows.some((row) => row.id === saved.id))
      void this.restore(saved);
  }

  disconnectedCallback(): void {
    if (this.remember && this.scope && !this.scope.disposed) {
      const anchor = this.anchor();
      if (anchor) {
        const saved = anchors.get(this.scope) ?? new Map<string, ListAnchor>();
        saved.set(this.label, anchor);
        anchors.set(this.scope, saved);
      }
    }
    this.scope = undefined;
    super.disconnectedCallback();
  }

  static styles = [
    ...ConsoleWindowedList.styles,
    css`
      :host {
        --console-list-height: 52dvh;
      }
      .entry,
      .entry-body {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        overflow-wrap: anywhere;
        white-space: normal;
      }
      .entry {
        display: grid;
        gap: var(--sl-spacing-small);
        grid-template-columns: minmax(0, 2fr) minmax(0, 1fr) minmax(0, 1.5fr);
        min-height: var(--hit);
        align-items: center;
      }
      .entry > button {
        min-width: 0;
        overflow-wrap: anywhere;
        text-align: start;
        padding-inline: var(--sl-spacing-x-small);
        color: var(--console-link-color);
        font-weight: var(--sl-font-weight-semibold);
      }
      .entry > :last-child {
        text-align: end;
      }
      .entry > :nth-child(2) {
        max-width: 100%;
        justify-self: start;
      }
      .preference-description,
      .chat-delivery {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin-top: var(--sl-spacing-x-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .entry,
        .entry > button {
          min-height: 44px;
        }
      }
      summary.entry {
        cursor: pointer;
      }
      summary.entry strong::before {
        content: '›';
        display: inline-block;
        margin-inline-end: var(--sl-spacing-small);
        color: var(--console-link-color);
      }
      details[open] > summary.entry strong::before {
        transform: rotate(90deg);
      }
      .entry-body h2,
      .entry-body h3 {
        font-size: var(--console-text-card-title);
        margin: 0;
      }
      .entry-body a {
        color: var(--console-link-color);
      }
      .entry-body {
        line-height: var(--console-prose-leading);
      }
      article.entry-body p {
        white-space: pre-wrap;
      }
      .entry-body p {
        margin: var(--sl-spacing-small) 0;
      }
      .entry-body > section {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-medium);
      }
      .actions,
      .heading,
      .window-line {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
      }
      .window-line {
        justify-content: space-between;
      }
      .muted,
      .entry-body small,
      .entry small {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .stack,
      .windows {
        display: grid;
        gap: var(--sl-spacing-x-small);
      }
      .meter {
        height: var(--sl-spacing-2x-small);
        background: var(--console-hairline);
      }
      .meter > span {
        display: block;
        height: 100%;
        background: var(--sl-color-neutral-600);
      }
      .meter.warning > span {
        background: var(--sl-color-warning-600);
      }
      .meter.danger > span {
        background: var(--sl-color-danger-600);
      }
      sl-button,
      sl-select,
      sl-input {
        max-width: 100%;
        margin-block: var(--sl-spacing-2x-small);
      }
      sl-button::part(label) {
        white-space: normal;
        overflow-wrap: anywhere;
      }
      sl-button::part(base) {
        min-height: var(--hit);
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-button::part(base) {
          min-height: 44px;
        }
      }
      @container (max-width: 42rem) {
        .entry {
          grid-template-columns: minmax(0, 1fr) auto;
          gap: var(--sl-spacing-2x-small);
        }
        .entry > :last-child {
          grid-column: 1/-1;
          text-align: start;
        }
      }
    `,
  ];
}

async function settingsRead<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    signal,
    cache: 'no-store',
  });
  signal.throwIfAborted();
  if (!response.ok)
    throw new ApiError('Settings unavailable.', response.status);
  const result = await response.json();
  signal.throwIfAborted();
  return result;
}

/** Never put a raw response or a URL in the shared read cache. */
export function settingsPager<Row extends { id: string }, Data>(
  cache: ConsoleReadCache,
  options: {
    resource: string;
    path: string;
    filters?: Record<string, string>;
    countPath?: string;
    scope?: string;
    project: (data: Data) => Row[];
    changed: () => void;
    missing: () => void;
  }
): ConsolePager<Row> {
  const { resource, path, filters, countPath, project, changed } = options;
  async function read<T>(
    query: URLSearchParams,
    signal: AbortSignal,
    url = path
  ): Promise<T> {
    try {
      return await settingsRead<T>(url + '?' + query, signal);
    } catch (error) {
      if (
        !signal.aborted &&
        error instanceof ApiError &&
        [404, 405].includes(error.status)
      ) {
        cache.invalidate(resource, resource + '.count');
        options.missing();
      }
      throw error;
    }
  }
  return new ConsolePager(
    cache,
    { resource, filters, range: options.scope },
    {
      async page(cursor, limit, signal) {
        const query = new URLSearchParams({ ...filters, limit: String(limit) });
        if (cursor) query.set('cursor', cursor);
        const items = project(await read<Data>(query, signal));
        return {
          items,
          nextCursor: items.length === limit ? items[limit - 1].id : null,
        };
      },
      async count(signal) {
        const query = new URLSearchParams(filters);
        if (!countPath) query.set('count_only', 'true');
        const count = await read<ConsoleCount>(query, signal, countPath);
        if (!Number.isInteger(count.matched) || !Number.isInteger(count.total))
          throw new Error();
        return count;
      },
    },
    changed
  );
}

export function settingsRows<Row extends { id: string }>(
  pager: ConsolePager<Row> | undefined,
  label: string,
  empty: string,
  render: (row: Row) => TemplateResult
): TemplateResult {
  const count = pager?.count;
  const rows = pager?.rows ?? [];
  const noun =
    count?.matched === 1 ? label.replace(/ies$/, 'y').replace(/s$/, '') : label;
  const failed = pager?.pageFailed || pager?.countFailed;
  const stale = pager?.staleSince;
  return html`
    <div
      role="status"
      class="settings-meta"
      data-skeleton-count
      style="min-height:var(--sl-spacing-large);padding-top:var(--sl-spacing-x-small)"
    >
      ${count && count.total ? `${rows.length} of ${count.matched} ${noun}${count.matched !== count.total ? ' · ' + count.total + ' total' : ''}` : nothing}
    </div>
    ${
      failed
        ? html`<p role="alert">
            Could not refresh ${pager?.pageFailed ? label : 'the count'}.
            ${stale ? 'Last checked ' + formatRelativeTime(new Date(stale).toISOString()) + '.' : nothing}
            <sl-button size="small" @click=${() => pager?.retry()}
              >Retry</sl-button
            >
          </p>`
        : nothing
    }
    ${
      pager?.ready && !rows.length
        ? html`<p>${empty}</p>`
        : pager?.pageFailed && !pager.ready
          ? nothing
          : html` <settings-window
              remember
              .label=${label}
              .rows=${rows}
              .count=${count}
              .present=${(row: Row) => ({ id: row.id, content: render(row) })}
              .loading=${!pager?.ready}
              .fetching=${pager?.loading}
              .more=${pager?.hasMore && (!count || pager.countFailed || count.matched > rows.length)}
              @load-more=${() => pager?.loadMore()}
            ></settings-window>`
    }
  `;
}
