import { html, nothing } from 'lit';
import { ConsolePager } from '../../console-paging';
import { ConsoleReadCache } from '../../console-read-cache';
import { type ConsoleRow } from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import { sessionTitle } from '../../utils/session-title';
import { sessionHref, openSessionWindow } from '../../utils/session-window';
import { formatCount } from '../../utils/count-format';
import { formatUsd } from '../../utils/money';
import { formatLocalDateTime } from '../../utils/date';
import type {
  RuntimeSessionSummary,
  GatewayUsageSearchResultItem,
} from '../../types';
import { readModel } from './model-data';

interface Activity {
  id: string;
  name: string;
  time: string | null;
  session?: string;
  run?: string;
  cost: number | null;
  tokens: number;
  state: string;
}
type Entry = RuntimeSessionSummary | GatewayUsageSearchResultItem;

function project(row: Entry): Activity {
  if ('api_usage_id' in row)
    return {
      id: row.api_usage_id,
      name: row.flow_name || row.method + ' ' + row.endpoint,
      time: row.timestamp,
      session: row.runtime_session_id || undefined,
      run: row.flow_execution_id || undefined,
      cost: row.unpriced ? null : row.estimated_cost,
      tokens: row.token_usage.total_tokens,
      state: row.outcome === 'error' ? 'Failed' : 'Succeeded',
    };
  return {
    id: row.id,
    name: sessionTitle(row),
    time: row.last_activity_at || row.started_at,
    session: row.id,
    run: row.flow_execution_id || undefined,
    cost: row.estimated_cost,
    tokens: row.token_usage.total_tokens,
    state: row.ended_at ? 'Ended' : 'Live',
  };
}

export class ModelActivity {
  readonly pager: ConsolePager<Activity>;
  private excerpts = new Map<string, string>();
  private privateCache?: ConsoleReadCache;
  private stop?: () => void;
  constructor(
    private cache: ConsoleReadCache,
    model: string,
    private sessions: boolean,
    range: string,
    dates: { startDate?: string; endDate?: string },
    query: string,
    changed: () => void
  ) {
    const params = new URLSearchParams();
    if (dates.startDate) params.set('start_date', dates.startDate);
    if (dates.endDate) params.set('end_date', dates.endDate);
    if (query) params.set('query', query);
    const kind = sessions ? 'runtime-sessions' : 'interactions';
    const path = '/' + encodeURIComponent(model) + '/' + kind + '?' + params;
    const read = (offset: number, limit: number, signal: AbortSignal) =>
      readModel<{ items: Entry[]; total: number | null; has_more: boolean }>(
        path + '&offset=' + offset + '&limit=' + limit,
        signal
      );
    // Keep searches and captured text local to this mounted tab.
    if (query) this.privateCache = new ConsoleReadCache(cache.scope);
    const excerpts = this.excerpts;
    this.stop = cache.onDispose(() => {
      excerpts.clear();
      this.privateCache?.dispose();
    });
    this.pager = new ConsolePager(
      this.privateCache || cache,
      {
        resource: 'model.activity',
        filters: { model, kind, projection: 2 },
        range,
      },
      {
        async page(cursor, limit, signal) {
          const offset = Number(cursor);
          const result = await read(offset, limit, signal);
          signal.throwIfAborted();
          for (const row of result.items)
            if ('api_usage_id' in row)
              excerpts.set(row.api_usage_id, row.excerpt);
          const end = offset + result.items.length;
          return {
            items: result.items.map(project),
            nextCursor:
              result.has_more || end < (result.total ?? 0) ? String(end) : null,
          };
        },
        async count(signal) {
          const { total } = await read(0, 0, signal);
          if (total == null) throw new Error('Count unavailable');
          return { matched: total, total };
        },
      },
      changed
    );
    void this.pager.refresh();
  }
  disconnect(): void {
    this.stop?.();
    this.pager.disconnect();
    this.privateCache?.dispose();
    this.excerpts.clear();
  }
  private window(id: string): unknown {
    return html`<a
      href=${sessionHref(id)}
      @click=${(e: MouseEvent) => openSessionWindow(e, this.cache.scope.account, id)}
      >Open in window</a
    >`;
  }
  private present = (r: Activity): ConsoleRow => {
    const run = r.run ? '/console/runs/' + encodeURIComponent(r.run) : '';
    const link = r.session ? sessionHref(r.session) : '';
    return {
      id: r.id,
      name: r.name,
      href:
        (this.sessions ? link : run || link) ||
        '/console/spend/gateway?request=' + encodeURIComponent(r.id),
      facts: [
        r.state,
        r.cost == null ? 'Unknown' : formatUsd(r.cost) + ' est.',
        formatCount(r.tokens),
        r.time ? formatLocalDateTime(r.time) : 'Unknown',
      ],
      annotation: this.sessions && r.session ? this.window(r.session) : nothing,
      actions: html`${this.excerpts.get(r.id) ? html`<p>${this.excerpts.get(r.id)}</p>` : nothing}
      ${run ? html`<a href=${run}>Open run case</a>` : nothing}
      ${!this.sessions && r.session ? html`<a href=${link}>Open session</a> ${this.window(r.session)}` : nothing}`,
    };
  };
  render(): unknown {
    const pager = this.pager;
    const label = this.sessions ? 'Sessions' : 'Captured requests';
    return html`<h2>
        ${label}
        <span class="muted" role="status"
          >${pager.count?.matched.toLocaleString() ?? ''}</span
        >
      </h2>
      ${pager.pageFailed || pager.countFailed ? html`<p role="alert">Could not load ${label.toLowerCase()}. <sl-button size="small" @click=${() => pager.retry()}>Retry</sl-button></p>` : nothing}
      ${pager.ready && !pager.rows.length ? html`<p>No ${label.toLowerCase()} in this period.</p>` : html`<console-windowed-list records .label=${label} .rows=${pager.rows} .count=${pager.count} .columns=${[this.sessions ? 'Session' : 'Request', 'State', 'Cost', 'Tokens', 'Time'].map((label) => ({ label }))} .present=${this.present} .loading=${!pager.ready && !pager.pageFailed} .more=${pager.hasMore} .fetching=${pager.loading} @load-more=${() => pager.loadMore()}></console-windowed-list>`}`;
  }
}
