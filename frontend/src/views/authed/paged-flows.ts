import { focusFormTitle, type FormRequest } from '../../services/console-form';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import { html, nothing, type LitElement } from 'lit';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  ApiError,
  fetchWithAuth,
  flowWriteErrorMessage,
  type FlowSummary,
} from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import { type ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import '../../components/console-route-skeleton';
import {
  type ConsoleWindowedList,
  type ConsoleRow,
  type ListAnchor,
} from '../../components/console-windowed-list';
import '../../components/console-windowed-list';
import { warmOnIntent } from '../../console-intent';
import { ConsoleWrites } from '../../console-optimistic-write';
import {
  CONSOLE_PAGE_SIZE,
  ConsolePager,
  type CursorSource,
} from '../../console-paging';
import { type ConsoleReadCache, readStatus } from '../../console-read-cache';
import { enterConsolePage } from '../../console-transition';
import { hasPermission } from '../../permissions';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { formatLocalDateTime, formatRelativeTime } from '../../utils/date';
import { flowTriggerSummary } from '../../utils/flow-trigger';
import { type FlowListSession, flowsRoute } from './flows-route';

const flows = REST_API_PREFIX + '/flows';
const affected = ['flows', 'flows.count', 'flow.summary', 'home'];
const anchors = new WeakMap<ConsoleReadCache, ListAnchor>();

/** Project presentation values only. Execution subjects and flow configuration stay out. */
interface FlowRow {
  id: string;
  name: string;
  enabled: boolean;
  trigger: string;
  last?: string;
  runId?: string;
  runs?: number;
}

function project(summary: FlowSummary): FlowRow {
  const stats = summary.execution_stats;
  return {
    id: summary.id,
    name: summary.name,
    enabled: summary.is_enabled,
    trigger: flowTriggerSummary({
      trigger_event_source: summary.trigger_event_source ?? undefined,
      trigger_event_types: summary.trigger_event_types ?? undefined,
      schedule_state: summary.schedule_state,
    }).label,
    last: stats?.last_run?.start_time as string | undefined,
    runId: stats?.last_run?.id as string | undefined,
    runs:
      typeof stats?.total_execs === 'number' ? stats.total_execs : undefined,
  };
}

async function read(path: string, signal: AbortSignal): Promise<Response> {
  const response = await fetchWithAuth(flows + path, { signal, passive: true });
  if (!response.ok)
    throw new ApiError('Could not load flows.', response.status);
  return response;
}

function total(response: Response): number | undefined {
  const header = response.headers.get('X-Total-Count');
  return header && /^\d+$/.test(header) ? Number(header) : undefined;
}

/** The existing API orders by created_at and id and accepts a visible-row offset. */
const source: CursorSource<FlowRow> = {
  async page(cursor, limit, signal) {
    const skip = Number(cursor);
    const response = await read(
      `/summary?skip=${skip}&limit=${limit}&include_stats=true`,
      signal
    );
    const items: FlowRow[] = (await response.json()).map(project);
    const end = skip + items.length;
    return {
      items,
      nextCursor:
        items.length === limit && end < (total(response) ?? Infinity)
          ? String(end)
          : null,
    };
  },
  async count(signal) {
    // Same visibility predicate. limit=0 returns just the authorized total.
    const count = total(await read('?limit=0', signal));
    if (count === undefined) throw new Error('Count unavailable');
    return { matched: count, total: count };
  },
};

const listQuery = { resource: 'flows', sort: 'created_at,id' };

/**
 * Warm the list's module and first page on a navigation link's intent, keyed
 * exactly as the pager reads it, so the visit starts from the cache.
 */
export function warmFlowsList(session: FlowListSession): () => void {
  return warmOnIntent({
    cache: session.cache,
    allowed: () =>
      session.enabled && hasPermission(session.permissions, 'view_flows'),
    load: consoleRouteLoaders['flows-view'],
    query: { ...listQuery, cursor: null },
    summary: (signal) => source.page(null, CONSOLE_PAGE_SIZE, signal),
  });
}

/** The opt-in list shares the existing flows-view route and leaves its legacy path intact. */
export class PagedFlows {
  private readonly pager: ConsolePager<FlowRow>;
  private readonly writes: ConsoleWrites;
  private readonly pending = new Map<string, boolean>();
  private readonly cache: ConsoleReadCache;
  private readonly cleanup: Array<() => void> = [];
  private message = '';
  private timer?: number;
  private connected = true;

  constructor(
    private readonly host: LitElement,
    private readonly session: FlowListSession,
    changed: (busy: boolean) => void
  ) {
    this.cache = session.cache;
    this.writes = new ConsoleWrites(this.cache);
    this.pager = new ConsolePager(this.cache, listQuery, source, () => {
      if (this.connected)
        changed(!this.pager.ready && !this.pager.pageFailed && this.allowed);
    });
  }

  private get allowed(): boolean {
    return (
      !this.cache.disposed &&
      hasPermission(this.session.permissions, 'view_flows')
    );
  }

  private get list(): ConsoleWindowedList<FlowRow> | null {
    return this.host.renderRoot.querySelector('console-windowed-list');
  }

  connect(): void {
    if (!this.allowed) return;
    void this.pager.refresh();
    const unsubscribe = unifiedWebSocketManager.subscribe(
      'flow_executions',
      () => {
        if (this.timer !== undefined || !this.allowed) return;
        this.timer = window.setTimeout(() => {
          this.timer = undefined;
          this.cache.invalidate(...affected);
          void this.pager.refresh();
        }, 1000);
      }
    );
    this.cleanup.push(
      unsubscribe,
      this.cache.onDispose(() => this.disconnect())
    );
    void this.host.updateComplete.then(async () => {
      if (!this.connected) return;
      const skeleton = this.host.renderRoot.querySelector<ConsoleRouteSkeleton>(
        'console-route-skeleton'
      );
      if (!skeleton) return;
      if (!this.session.transitioned)
        this.cleanup.push(enterConsolePage(skeleton));
      await skeleton.updateComplete;
      if (!this.connected) return;
      const anchor = this.session.back && anchors.get(this.cache);
      if (anchor && this.list) await this.list.restore(anchor);
      else skeleton.focusHeading();
    });
  }

  disconnect(): void {
    this.connected = false;
    const anchor = this.list?.anchor();
    if (anchor && this.allowed) anchors.set(this.cache, anchor);
    if (this.cache.disposed) anchors.delete(this.cache);
    this.pending.clear();
    this.message = '';
    clearTimeout(this.timer);
    for (const release of this.cleanup.splice(0)) release();
    this.pager.disconnect();
    this.host.requestUpdate();
  }

  /**
   * Row intent only fetches the detail page's module. There is no per-id
   * summary endpoint, and an offset read can miss after inserts or deletes,
   * so a row never warms data.
   */
  private rowModule?: Promise<unknown>;
  private warmRow = (): void => {
    if (this.cache.disposed || !this.connected || !this.allowed) return;
    this.rowModule ??= consoleRouteLoaders['flow-view']().catch(() => {
      this.rowModule = undefined;
    });
  };

  private pauseSelection: string | null = null;

  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (
      id !== 'flow.pause' ||
      signal.aborted ||
      !this.allowed ||
      !hasPermission(this.session.permissions, 'edit_flows')
    )
      return;
    this.pauseSelection = '';
    signal.addEventListener('abort', this.closePause, { once: true });
    this.host.requestUpdate();
    await focusFormTitle(this.host, signal);
  }

  private closePause = (): void => {
    this.pauseSelection = null;
    this.host.requestUpdate();
  };

  /** Find never chooses or changes a flow on the person's behalf. */
  private renderPause(): unknown {
    if (this.pauseSelection === null) return nothing;
    const pager = this.pager;
    const enabled = pager.rows.filter((row) => row.enabled);
    const selected = enabled.find((row) => row.id === this.pauseSelection);
    return html`<sl-dialog
      label="Pause flow"
      open
      @sl-request-close=${this.closePause}
    >
      <p>Active runs will finish. No new runs will start.</p>
      <sl-select
        label="Flow"
        placeholder="Choose a flow"
        .value=${this.pauseSelection}
        @sl-change=${(event: Event) => {
          this.pauseSelection = (event.target as HTMLSelectElement).value;
          this.host.requestUpdate();
        }}
      >
        ${enabled.map((row) => html`<sl-option value=${row.id}>${row.name} · ${row.trigger}</sl-option>`)}
      </sl-select>
      ${
        pager.pageFailed
          ? html`<p role="alert">
              Could not load flows.
              <button @click=${() => pager.retry()}>Retry</button>
            </p>`
          : pager.loading
            ? html`<p role="status">Loading flows…</p>`
            : pager.hasMore
              ? html`<sl-button @click=${() => pager.loadMore()}
                  >Load more</sl-button
                >`
              : !enabled.length
                ? html`<p>No enabled flows.</p>`
                : nothing
      }
      <sl-button slot="footer" @click=${this.closePause}>Cancel</sl-button>
      <sl-button
        slot="footer"
        variant="primary"
        ?disabled=${!selected || pager.pageFailed || !!pager.staleSince || this.writes.busy(selected.id)}
        @click=${(event: MouseEvent) => {
          if (!selected?.enabled || this.pauseSelection !== selected.id) return;
          this.closePause();
          void this.toggle(selected, event.currentTarget as HTMLButtonElement);
        }}
        >Pause flow</sl-button
      >
    </sl-dialog>`;
  }

  private async toggle(row: FlowRow, button: HTMLButtonElement): Promise<void> {
    if (
      !this.connected ||
      !this.allowed ||
      !hasPermission(this.session.permissions, 'edit_flows')
    )
      return;
    const next = !row.enabled;
    const path = '/' + encodeURIComponent(row.id);
    this.message = '';
    await this.writes.run({
      key: row.id,
      invalidate: affected,
      pending: () => {
        this.pending.set(row.id, next);
        this.host.requestUpdate();
        return () => {
          this.pending.delete(row.id);
          this.host.requestUpdate();
        };
      },
      send: async () => {
        const response = await fetchWithAuth(flows + path, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ is_enabled: next }),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok)
          throw new ApiError(
            flowWriteErrorMessage(data, 'Could not update this flow.'),
            response.status
          );
        if (typeof data?.is_enabled !== 'boolean')
          throw new Error('Missing receipt');
        return data.is_enabled as boolean;
      },
      verify: async () => {
        const response = await fetchWithAuth(flows + path, { passive: true });
        if (!response.ok)
          throw new ApiError('Could not check this flow.', response.status);
        const actual = await response.json();
        if (typeof actual.is_enabled !== 'boolean')
          throw new Error('Missing state');
        return actual.is_enabled as boolean;
      },
      commit: (enabled) => {
        this.pending.delete(row.id);
        const current = this.pager.rows.find((item) => item.id === row.id);
        if (current) current.enabled = enabled;
        if (this.connected) void this.pager.refresh();
      },
      refused: (error, verified) => {
        if (verified === next) return;
        this.message =
          verified !== undefined ||
          readStatus(error) === 409 ||
          readStatus(error) === 412
            ? 'This flow changed. Check its current state.'
            : error instanceof ApiError
              ? error.message
              : 'Could not confirm the change. Refresh before trying again.';
      },
      focus: () => {
        if (button.isConnected) button.focus({ preventScroll: true });
      },
    });
    this.host.requestUpdate();
  }

  private row(row: FlowRow, index: number): ConsoleRow {
    const pending = this.pending.get(row.id);
    const state =
      pending !== undefined
        ? html`<sl-badge class="chip" variant="neutral" pill
            >${pending ? 'Resuming…' : 'Pausing…'}</sl-badge
          >`
        : row.enabled
          ? html`<sl-badge class="chip" variant="success" pill
              >Enabled</sl-badge
            >`
          : html`<sl-badge class="chip" variant="neutral" pill
              >Paused</sl-badge
            >`;
    const href = '/console/flows/' + encodeURIComponent(row.id);
    const last =
      row.last && row.runId
        ? html`<a
            href=${'/console/flows/executions/' + encodeURIComponent(row.runId)}
            ><time datetime=${row.last} title=${formatLocalDateTime(row.last)}
              >${formatRelativeTime(row.last)}</time
            ></a
          >`
        : row.runs === 0
          ? 'Never run'
          : '—';
    return {
      id: row.id,
      name: row.name,
      href,
      warm: this.warmRow,
      facts: [state, row.trigger, last, row.runs?.toLocaleString() ?? '—'],
      actions: hasPermission(this.session.permissions, 'edit_flows')
        ? html` <button
              type="button"
              aria-disabled=${this.writes.busy(row.id)}
              @click=${(event: MouseEvent) => this.toggle(row, event.currentTarget as HTMLButtonElement)}
            >
              ${row.enabled ? 'Pause' : 'Resume'}
            </button>
            <a href=${href + '?edit=true'}>Edit</a>`
        : nothing,
    };
  }

  render(): unknown {
    if (!this.allowed)
      return html`<p role="alert">Access to flows is unavailable.</p>`;
    const pager = this.pager;
    const shape = flowsRoute(this.session);
    const empty = pager.ready && !pager.rows.length;
    const failed = pager.pageFailed || pager.countFailed;
    const age = pager.staleSince;
    return html`<console-route-skeleton
        .shape=${shape}
        .busy=${!pager.ready && !pager.pageFailed}
        .empty=${empty}
        .count=${pager.count}
      >
        ${
          failed || this.message
            ? html`<div slot="notice" role="alert">
                ${this.message || (pager.pageFailed ? 'Could not load flows.' : 'Could not load the flow count.')}
                ${age ? 'Showing results saved ' + formatRelativeTime(new Date(age).toISOString()) + '.' : nothing}
                <sl-button
                  size="small"
                  @click=${async () => {
                    this.message = '';
                    await pager.retry();
                    if (!pager.pageFailed)
                      for (const row of pager.rows)
                        this.writes.verified(row.id);
                    this.host.requestUpdate();
                  }}
                  >Retry</sl-button
                >
              </div>`
            : nothing
        }
        ${
          empty
            ? html`<p>Flows run agents when an event happens.</p>`
            : pager.ready
              ? html`
                  <console-windowed-list
                    label="Flows"
                    .columns=${shape.columns}
                    .count=${pager.count}
                    .rows=${pager.rows}
                    .present=${(row: FlowRow, i: number) => this.row(row, i)}
                    .more=${pager.hasMore}
                    .fetching=${pager.loading}
                    @load-more=${() => pager.loadMore()}
                  ></console-windowed-list>
                `
              : nothing
        } </console-route-skeleton
      >${this.renderPause()}`;
  }
}
