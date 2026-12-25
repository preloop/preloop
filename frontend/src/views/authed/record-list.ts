import { css, html, nothing, type LitElement, type TemplateResult } from 'lit';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import {
  ConsolePager,
  countLabel,
  primePage,
  type CursorSource,
  type CursorPage,
  type ConsoleCount,
} from '../../console-paging';
import { type ConsoleSession, isHistoryTraversal } from '../../console-session';
import { type ConsoleReadCache } from '../../console-read-cache';
import {
  type ConsoleColumn,
  type ConsoleRow,
  type ConsoleWindowedList,
  type ListAnchor,
} from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';

export type Selection = Record<string, string | number | boolean | string[]>;
export interface Retention {
  days: number;
  held: boolean;
  eligible_at: string | null;
  dry_run: boolean;
  purge_enabled: boolean;
  source: string;
}

export function kept(value: Retention): string {
  if (value.held) return 'Held until released';
  if (!value.purge_enabled || value.dry_run || !value.eligible_at)
    return 'No scheduled removal';
  return (
    'Eligible from ' +
    new Date(value.eligible_at).toLocaleDateString(undefined, {
      timeZone: 'UTC',
    }) +
    ' UTC'
  );
}

export async function recordRead<T>(
  url: string,
  signal?: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(REST_API_PREFIX + url, {
    signal,
    ...(body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))).detail;
    throw Object.assign(
      new Error(
        typeof detail === 'string' ? detail : 'Could not load this selection.'
      ),
      { status: response.status }
    );
  }
  return response.json();
}

export function badge(label: string, variant = 'neutral'): TemplateResult {
  switch (variant) {
    case 'success':
      return html`<sl-badge class="chip" pill variant="success"
        >${label}</sl-badge
      >`;
    case 'warning':
      return html`<sl-badge class="chip" pill variant="warning"
        >${label}</sl-badge
      >`;
    case 'danger':
      return html`<sl-badge class="chip" pill variant="danger"
        >${label}</sl-badge
      >`;
    default:
      return html`<sl-badge class="chip" pill variant="neutral"
        >${label}</sl-badge
      >`;
  }
}

const anchors = new WeakMap<ConsoleReadCache, Map<string, ListAnchor>>();

function recordPage<T>(
  path: string,
  selection: Selection
): CursorSource<T>['page'] {
  return (cursor, limit, signal) =>
    recordRead<CursorPage<T>>(
      path +
        '/page?limit=' +
        limit +
        (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''),
      signal,
      selection
    );
}

/** Read a record list's first page before its page opens. */
export function primeRecords(
  cache: ConsoleReadCache,
  resource: string,
  path: string,
  selection: Selection,
  cacheFilters: Selection
): Promise<void> {
  return primePage(
    cache,
    { resource, filters: cacheFilters },
    { page: recordPage(path, selection) }
  );
}

/** Events and Artifacts share one scoped cache, cursor pager and viewport. */
export class RecordList<T extends { id: string }> {
  pager?: ConsolePager<T>;
  private key = '';
  private detach: () => void;
  constructor(
    private host: LitElement,
    readonly session: ConsoleSession,
    private resource: string,
    private path: string,
    private update: () => void
  ) {
    this.detach = session.cache.onDispose(() => {
      this.pager = undefined;
      this.update();
    });
  }

  private get table(): ConsoleWindowedList<T> | null {
    return this.host.renderRoot?.querySelector('console-windowed-list');
  }

  private position?: ListAnchor;
  rememberPosition(): void {
    this.position = this.table?.anchor();
  }

  returnToPosition(): void {
    const saved = this.position;
    this.position = undefined;
    if (saved)
      void this.host.updateComplete.then(() => this.table?.restore(saved));
  }

  disconnect(): void {
    const anchor = this.position ?? this.table?.anchor();
    const cache = this.session.cache;
    if (anchor && !cache.disposed) {
      const saved = anchors.get(cache) ?? new Map();
      saved.set(this.resource, { ...anchor, key: this.key });
      anchors.set(cache, saved);
    }
    this.detach();
    this.pager?.disconnect();
    this.pager = undefined;
  }

  load(selection: Selection, cacheFilters: Selection = selection): void {
    const cache = this.session.cache;
    if (cache.disposed) return;
    const initial = !this.pager;
    this.pager?.disconnect();
    this.key = JSON.stringify(cacheFilters);
    this.pager = new ConsolePager<T>(
      cache,
      { resource: this.resource, filters: cacheFilters },
      {
        page: recordPage<T>(this.path, selection),
        count: (signal) =>
          recordRead<ConsoleCount>(this.path + '/count', signal, selection),
      },
      this.update
    );
    void this.pager.refresh();
    const anchor = anchors.get(cache)?.get(this.resource) as
      (ListAnchor & { key: string }) | undefined;
    if (initial && isHistoryTraversal() && anchor?.key === this.key) {
      void this.host.updateComplete.then(() => this.table?.restore(anchor));
    }
  }

  count(): unknown {
    const count = this.pager?.count;
    return html`<span role="status" class="record-count" data-skeleton-count
      >${this.pager?.countFailed ? 'Count unavailable' : count ? countLabel(count) : html`<span class="pending-count"></span>`}</span
    >`;
  }

  render(
    title: string,
    columns: (string | ConsoleColumn)[],
    present: (item: T) => ConsoleRow,
    empty: unknown,
    shown?: (rows: readonly T[]) => T[]
  ): unknown {
    const pager = this.pager;
    if (this.session.cache.disposed)
      return html`<p role="alert">
        An admin can grant the required access. <a href="/console">Go back</a>
      </p>`;
    const failed = pager?.pageFailed || pager?.countFailed;
    return html` ${failed ? html`<p role="alert">${pager?.staleSince ? 'Last updated ' + new Date(pager.staleSince).toLocaleTimeString() + '. ' : ''}${pager?.pageTimedOut ? title + ' timed out.' : pager?.pageFailed ? 'Could not load ' + title + '.' : 'Count unavailable.'} <button @click=${() => pager?.retry()}>Retry</button></p>` : nothing}
    ${
      pager?.ready && !pager.rows.length
        ? empty
        : !pager?.ready && pager?.pageFailed
          ? nothing
          : html`<section class="record-table">
              <h2>${title}</h2>
              <console-windowed-list
                records
                .label=${title}
                .columns=${columns.map((c) => (typeof c === 'string' ? { label: c } : c))}
                .rows=${pager ? (shown?.(pager.rows) ?? pager.rows) : []}
                .count=${pager?.count}
                .present=${present}
                .loading=${!pager?.ready}
                .more=${pager?.hasMore ?? false}
                .fetching=${pager?.loading ?? false}
                @load-more=${() => pager?.loadMore()}
              ></console-windowed-list>
            </section>`
    }`;
  }
}

export const recordStyles = css`
  view-header sl-button[slot='main-column']::part(base) {
    min-height: 32px;
    align-items: center;
  }
  .records-page {
    font-size: var(--console-text-body);
    line-height: 1.55;
    min-width: 0;
    overflow-wrap: anywhere;
    --hit: 32px;
  }
  .records-page * {
    box-sizing: border-box;
  }
  .records-page h2 {
    margin: 0;
    font-size: var(--console-text-card-title);
    font-weight: 600;
  }
  .records-page .record-table,
  .records-page aside,
  .record-panel {
    background: var(--console-surface);
    border-radius: var(--sl-border-radius-large);
    box-shadow: var(--console-card-shadow);
  }
  .record-table > h2,
  .records-page aside,
  .record-panel {
    padding: var(--sl-spacing-medium) var(--sl-spacing-large);
  }
  .record-table > h2 {
    border-bottom: 1px solid var(--console-hairline);
  }
  .records-page aside {
    display: grid;
    align-content: start;
    gap: var(--sl-spacing-x-small);
  }
  .records-page aside p {
    margin: var(--sl-spacing-2x-small) 0;
  }
  .records-page aside a,
  .records-page aside .link {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-small);
    color: var(--console-link-color);
    min-height: var(--hit);
    text-decoration: none;
    font-weight: 400;
  }
  .records-page aside a:before,
  .records-page aside .link:before {
    content: '›';
  }
  .records-page .link {
    border: none;
    background: none;
    padding: 0;
    text-align: left;
    color: var(--console-link-color);
  }
  .record-grid {
    display: grid;
    grid-template-columns: minmax(0, 1.9fr) minmax(0, 1fr);
    align-items: start;
    gap: var(--sl-spacing-large);
  }
  .record-grid > div {
    min-width: 0;
  }
  /* The hairline spans the column, as in the mock; capping the strip itself
     left a short stray line. The columns are capped instead. */
  .record-facts {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(8rem, 16rem));
    gap: var(--sl-spacing-small) var(--sl-spacing-x-large);
    border-top: 1px solid var(--console-hairline);
    padding-block: var(--sl-spacing-medium);
    margin: 0;
  }
  .record-facts > div {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  #selected-event {
    min-height: 60dvh;
  }
  #selected-event ~ * {
    display: none;
  }
  .record-facts dd:empty {
    background: var(--console-hairline);
    border-radius: var(--sl-border-radius-small);
    height: var(--sl-spacing-medium);
    margin-block: var(--sl-spacing-2x-small);
  }
  .record-facts dt,
  .record-count,
  .records-page .meta,
  .records-page label {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .record-facts dd {
    min-height: 1.55em;
    font-size: var(--console-text-card-title);
    font-weight: 600;
    margin: 0;
  }
  .pending-count {
    display: inline-block;
    height: var(--sl-spacing-small);
    width: 5rem;
    border-radius: var(--sl-border-radius-small);
    background: var(--console-hairline);
  }
  .record-count {
    min-inline-size: 16ch;
    text-align: end;
    margin-left: auto;
    white-space: nowrap;
  }
  .record-tools {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
    margin-bottom: var(--sl-spacing-medium);
  }
  .records-page input,
  .records-page select,
  .records-page button,
  .records-page summary {
    font: inherit;
    font-size: var(--console-text-meta);
    color: inherit;
    min-height: var(--hit);
    min-width: var(--hit);
    max-width: 100%;
    border-radius: var(--sl-border-radius-medium);
    border: 1px solid var(--console-hairline);
    background: var(--console-button-face);
    padding: 0 var(--sl-spacing-small);
  }
  .records-page label input,
  .records-page label select {
    display: block;
    width: 100%;
    color: var(--sl-color-neutral-900);
  }
  .records-page button,
  .records-page select,
  .records-page summary {
    cursor: pointer;
  }
  .records-page button:disabled {
    cursor: default;
    color: var(--console-meta-color);
  }
  .records-page summary {
    display: flex;
    align-items: center;
    width: fit-content;
  }
  .records-page button:hover,
  .records-page summary:hover {
    background: var(--console-hover-tint);
  }
  .record-tools input[type='search'] {
    flex: 1;
    min-width: 9rem;
  }
  .record-fields {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 12rem), 1fr));
    gap: var(--sl-spacing-small);
    margin-block: var(--sl-spacing-medium);
  }
  .record-panel {
    margin-bottom: var(--sl-spacing-medium);
  }
  .record-panel article {
    border-top: 1px solid var(--console-hairline);
    padding-block: var(--sl-spacing-small);
  }
  .record-panel article:first-of-type {
    margin-top: var(--sl-spacing-small);
  }
  .record-panel pre {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .records-page console-windowed-list {
    --console-list-height: 60dvh;
  }
  @media (max-width: 1199px) {
    .record-grid:has(#selected-event) aside {
      display: none;
    }
    .record-grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  @media (max-width: 767px), (pointer: coarse) {
    view-header sl-button[slot='main-column']::part(base) {
      min-height: 44px;
    }
    .records-page {
      --hit: 44px;
    }
    .record-tools {
      gap: var(--sl-spacing-x-small);
    }
    .records-page a {
      display: inline-flex;
      align-items: center;
      min-height: 44px;
      min-width: 44px;
    }
  }
  @media (max-width: 767px) {
    .record-tools input[type='search'] {
      flex-basis: 100%;
    }
    .record-facts {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      column-gap: var(--sl-spacing-medium);
    }
    .record-facts > div:last-child:nth-child(odd) {
      grid-column: 1 / -1;
    }
    .record-table > h2,
    .records-page aside,
    .record-panel {
      padding: var(--sl-spacing-medium);
    }
  }
`;
