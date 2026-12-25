import { pageFrameStyles } from '../../styles/page-frame';
import { pinControl } from '../../components/pin-view';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import {
  getRunners,
  type RunnerRecord,
  type RunnerSessionStarted,
} from '../../api';
import { focusConsoleHeading } from '../../console-transition';
import { Router } from '../../router';
import { onLiveReturn } from '../../utils/live-return';
import { randomUuid } from '../../utils/random-uuid';
import { type ConsoleSession } from '../../console-session';
import { ConsolePager, type CursorPage } from '../../console-paging';
import { type ConsoleReadCache, readStatus } from '../../console-read-cache';
import { warmOnIntent } from '../../console-intent';
import { consoleRouteLoaders } from '../../components/console-route-loaders';
import type { ListAnchor } from '../../components/console-windowed-list';
import { canStartRunnerSession, hasPermission } from '../../permissions';
import {
  querySessions,
  readSessionTurns,
  resolveSession,
  sessionViews,
  type SessionRow,
  type SavedSessionView,
  type SessionViewFilters,
  type SessionPage,
} from '../../session-reader-api';
import { matchSessionNames, mergeSessions } from '../../session-reader-data';
import { sessionHref } from '../../utils/session-window';
import { formatRelativeTime } from '../../utils/date';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { sessionsShape, sessionsPath } from './sessions-route';
import {
  chips,
  criteriaKey,
  criteriaLink,
  readCriteria,
  viewCriteria,
  type Criteria,
} from './session-criteria';
import type {
  SessionViews,
  ViewSelection,
} from '../../components/session-views';
import type { SessionTable } from '../../components/session-table';
import '../../components/session-table';
import '../../components/session-views';
import '../../components/new-runner-session-dialog';
import consoleStyles from '../../styles/console-styles.css?inline';
import { sessionControls } from '../../styles/session-controls';
import { pageTitle } from '../../utils/page-title';

const all: Criteria = { query: '', filters: { version: 2 } };
interface Visit {
  criteria: Criteria;
  view?: SavedSessionView;
  anchor?: ListAnchor;
}
const visits = new WeakMap<ConsoleReadCache, Map<string, Visit>>();
const queryKey = (criteria: Criteria) => ({
  resource: 'sessions',
  filters: { criteria: criteriaKey(criteria) },
});
type SavedPage = CursorPage<SessionRow> & { cost_withheld?: boolean };
const project = (page: SessionPage): SavedPage => ({
  items: page.items,
  nextCursor: page.next_cursor,
  cost_withheld: page.cost_withheld,
});

/** Warm only the opt-in page and its scoped first read. */
export function warmSessions(session: ConsoleSession): Promise<void> {
  return warmOnIntent({
    cache: session.cache,
    allowed: () =>
      session.enabled &&
      hasPermission(session.permissions, 'view_runtime_sessions'),
    load: consoleRouteLoaders['runtime-sessions-view'],
    query: { ...queryKey(all), cursor: null },
    summary: async (signal) =>
      project(await querySessions({ ...all, nest: true }, signal)),
  })();
}

@customElement('sessions-collection')
export class SessionsCollection extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @property() search = '';
  @state() private criteria: Criteria = all;
  @state() private selected?: SavedSessionView;
  @state() private pending = false;
  @state() private partial = false;
  @state() private newer = false;
  @state() private runners?: RunnerRecord[];
  @state() private runnerError = '';
  @state() private starting = false;
  private runnerRead?: AbortController;
  private saved = false;
  private missing = false;
  private pager?: ConsolePager<SessionRow>;
  @state() private confirmed = false;
  /** Matching subagents the list folds under their parents. */
  private nested = 0;
  private sourceRows?: SessionRow[];
  private rows: SessionRow[] = [];
  private previous: SessionRow[] = [];
  private names: SessionRow[] = [];
  private timer?: number;
  private cleanup: Array<() => void> = [];
  private anchor?: ListAnchor;
  private visit?: string;

  private get table(): SessionTable | null {
    return this.renderRoot.querySelector('session-table');
  }
  private get dialogs(): SessionViews {
    return this.renderRoot.querySelector<SessionViews>('session-views')!;
  }
  private get allowed(): boolean {
    return (
      this.session?.enabled &&
      !this.session.cache.disposed &&
      hasPermission(this.session.permissions, 'view_runtime_sessions')
    );
  }
  private get canStartSession(): boolean {
    return this.allowed && canStartRunnerSession(this.session.permissions);
  }
  private get modified(): boolean {
    return (
      !!this.selected &&
      criteriaKey(this.criteria) !== criteriaKey(viewCriteria(this.selected))
    );
  }

  protected willUpdate(changed: PropertyValues): void {
    if (
      changed.has('search') ||
      (changed.has('session') &&
        (changed.get('session') as ConsoleSession | undefined)?.cache !==
          this.session?.cache)
    ) {
      this.reset();
      if (this.session?.enabled && !this.session.cache.disposed)
        document.title = pageTitle('Sessions');
      if (!this.allowed) return;
      const { cache, permissions } = this.session;
      // Only a random reference travels in browser history. The search words,
      // selection and anchor stay in this reader's bounded, in-memory scope.
      const here = sessionsPath(location.pathname);
      this.visit = here
        ? history.state?.sessionsVisit || randomUuid()
        : undefined;
      const back = this.visit ? visits.get(cache)?.get(this.visit) : undefined;
      const initial = back ? back.criteria : readCriteria(this.search);
      if (
        initial.filters.sort === 'cost' &&
        !hasPermission(permissions, 'view_cost')
      )
        delete initial.filters.sort;
      this.criteria = initial;
      if (back) {
        this.selected = back.view;
        this.anchor = back.anchor;
      }
      if (here) {
        const url = new URL(location.href);
        url.pathname = '/console/sessions';
        if (url.searchParams.get('dialog') === 'new-session') {
          url.searchParams.delete('dialog');
          void this.startSession();
        }
        url.searchParams.delete('q');
        url.searchParams.delete('searchRef');
        history.replaceState(
          { ...history.state, sessionsVisit: this.visit },
          '',
          url
        );
      }
      this.cleanup.push(
        cache.onDispose(() => {
          visits.delete(cache);
          this.reset();
          this.requestUpdate();
        }),
        unifiedWebSocketManager.subscribe('runtime_sessions', this.changed),
        unifiedWebSocketManager.subscribe('managed_agents', this.changed),
        onLiveReturn(this.changed)
      );
      window.addEventListener('keydown', this.shortcut);
      this.load(!!back);
      void this.updateComplete.then(() => {
        const heading = this.renderRoot.querySelector('h1');
        if (heading && !this.anchor && !this.shadowRoot?.activeElement)
          focusConsoleHeading(heading);
      });
    }
  }

  private changed = (): void => {
    if (!this.allowed) return;
    this.newer = true;
    // Only what was saved is out of date. A read under way still finishes.
    this.session.cache.expire(
      'session.summary',
      'session.turns',
      'sessions.count',
      'home'
    );
  };

  private shortcut = (event: KeyboardEvent): void => {
    if (
      event.key !== '/' ||
      event.altKey ||
      event.metaKey ||
      event.ctrlKey ||
      event.defaultPrevented ||
      event
        .composedPath()
        .some(
          (el) =>
            el instanceof HTMLElement &&
            (el.isContentEditable ||
              el.matches(
                'input,textarea,select,dialog,sl-dialog,[role=textbox]'
              ))
        )
    )
      return;
    event.preventDefault();
    this.renderRoot.querySelector('input')?.focus();
  };

  private reset(): void {
    window.removeEventListener('keydown', this.shortcut);
    for (const release of this.cleanup.splice(0)) release();
    clearTimeout(this.timer);
    this.pager?.disconnect();
    this.pager = undefined;
    this.confirmed = false;
    this.sourceRows = undefined;
    this.runnerRead?.abort();
    this.starting = false;
    this.rows = [];
    this.visit = undefined;
    this.runners = this.selected = this.anchor = undefined;
    this.previous = this.names = [];
    this.criteria = all;
    this.saved =
      this.missing =
      this.pending =
      this.partial =
      this.newer =
        false;
    this.runnerError = '';
  }

  disconnectedCallback(): void {
    if (this.allowed && this.visit) {
      const cache = this.session.cache;
      const entries = visits.get(cache) ?? new Map<string, Visit>();
      entries.set(this.visit, {
        criteria: this.criteria,
        view: this.selected,
        anchor: this.table?.anchor(),
      });
      if (entries.size > 8) entries.delete(entries.keys().next().value!);
      visits.set(cache, entries);
    }
    this.reset();
    super.disconnectedCallback();
  }

  protected updated(): void {
    if (this.anchor && this.pager?.ready && this.table) {
      void this.table.restore(this.anchor);
      this.anchor = undefined;
    }
  }

  private warm = (row: SessionRow): void => {
    if (!this.allowed) return;
    const cache = this.session.cache;
    const id = row.id;
    const target = row.conversation_id
      ? { conversation_id: row.conversation_id }
      : row.runtime_session_id
        ? { runtime_session_id: row.runtime_session_id }
        : null;
    const allowed = () => this.allowed && this.isConnected;
    const load = consoleRouteLoaders['runtime-sessions-view'];
    warmOnIntent({
      cache,
      allowed,
      load,
      query: { resource: 'session.summary', filters: { id } },
      summary: (signal) => resolveSession(id, signal),
    })();
    if (target)
      warmOnIntent({
        cache,
        allowed,
        load,
        query: { resource: 'session.turns', filters: { id } },
        summary: (signal) => readSessionTurns(target, undefined, signal),
      })();
  };

  private load(back = false): void {
    if (!this.allowed) return;
    clearTimeout(this.timer);
    this.pager?.disconnect();
    const cache = this.session.cache;
    const criteria = this.criteria;
    const query = { ...criteria, query: criteria.query.trim() };
    const filtered = criteriaKey(criteria) !== criteriaKey(all);
    const view = this.modified ? undefined : this.selected;
    this.newer = this.missing = this.partial = false;
    const key = queryKey(criteria);
    this.confirmed = false;
    let refused = false;
    const check = (page: SessionPage) => {
      if (this.pager !== pager || refused) return;
      if (page.cost_withheld === true) {
        refused = true;
        this.confirmed = false;
      }
    };
    const pager: ConsolePager<SessionRow> = new ConsolePager(
      cache,
      view ? { ...key, filters: { ...key.filters, view: view.id } } : key,
      {
        page: async (cursor, limit, signal) => {
          let page: SessionPage;
          if (view) {
            try {
              const result = await sessionViews.run(
                view.id,
                cursor ?? undefined,
                signal
              );
              signal.throwIfAborted();
              if (!('items' in result.search)) throw new Error('View changed');
              if (
                criteriaKey(viewCriteria(result.saved_search)) !==
                criteriaKey(criteria)
              ) {
                this.select({
                  criteria: viewCriteria(result.saved_search),
                  view: result.saved_search,
                });
                signal.throwIfAborted();
              }
              this.selected = result.saved_search;
              page = result.search;
            } catch (error) {
              if (!signal.aborted && readStatus(error) === 404) {
                this.missing = true;
                this.selected = undefined;
                this.previous = this.names = [];
                this.criteria = all;
                cache.invalidate('session.views', 'sessions', 'sessions.count');
              }
              throw error;
            }
          } else
            page = await querySessions(
              { ...query, nest: true, cursor, limit },
              signal
            );
          signal.throwIfAborted();
          check(page);
          this.partial = page.coverage === 'names_only';
          return project(page);
        },
        count: async (signal) => {
          let nested = 0;
          const count = async (value: Criteria): Promise<number> => {
            const page = await querySessions(
              { ...value, nest: true, count_only: true },
              signal
            );
            signal.throwIfAborted();
            check(page);
            if (value === query) nested = page.nested ?? 0;
            return page.total;
          };
          const [matched, total] = await Promise.all([
            count(query),
            filtered ? count(all) : undefined,
          ]);
          this.nested = nested;
          return { matched, total: total ?? matched };
        },
      },
      () => {
        if (this.pager !== pager) return;
        // The answer decides, whoever asked for it: a link rested on before
        // the visit may have started the read this list joined.
        if (!refused && !pager.loading && !pager.pageFailed)
          this.confirmed =
            pager.ready &&
            pager.pages.every(
              (page: SavedPage) => page.cost_withheld === false
            );
        if (this.sourceRows !== pager.rows) {
          this.sourceRows = pager.rows;
          this.rows = mergeSessions([], pager.rows);
        }
        if (pager.ready || pager.pageFailed) {
          this.pending = false;
          if (pager.ready) {
            this.previous = [];
            if (!criteria.query.trim()) this.names = this.rows;
          }
        }
        this.requestUpdate();
      }
    );
    this.pager = pager;
    void pager.refresh(back);
  }

  private select({ criteria, view, saved }: ViewSelection): void {
    if (
      criteria.filters.sort === 'cost' &&
      !hasPermission(this.session.permissions, 'view_cost')
    ) {
      // The server rejects a cost sort without this grant. Keep the saved
      // definition intact and show the permitted ordering as a changed view.
      criteria = {
        ...criteria,
        filters: { ...criteria.filters, sort: 'live' },
      };
    }
    this.selected = view;
    this.criteria = criteria;
    if (this.visit && sessionsPath(location.pathname)) {
      const url = new URL(location.href);
      url.search = new URL(criteriaLink(criteria)).search;
      if (criteria.filters.can_continue) {
        url.searchParams.delete('can_continue');
        url.searchParams.set('view', 'continue');
      }
      history.replaceState(history.state, '', url);
    }
    this.saved = !!saved;
    this.previous = this.names = [];
    this.pending = false;
    this.load();
  }

  private change(
    filters: SessionViewFilters,
    query = this.criteria.query
  ): void {
    this.select({ criteria: { query, filters }, view: this.selected });
  }

  private find(event: Event): void {
    const query = (event.target as HTMLInputElement).value;
    const displayed = this.rows.length ? this.rows : this.previous;
    const local = matchSessionNames(
      this.names.length ? this.names : displayed,
      query
    );
    this.previous = local.length ? local : displayed;
    this.pager?.disconnect();
    this.pager = undefined;
    this.confirmed = false;
    this.criteria = { ...this.criteria, query };
    this.pending = true;
    this.saved = this.partial = false;
    clearTimeout(this.timer);
    if (!query.trim()) this.load();
    else this.timer = window.setTimeout(() => this.load(), 200);
  }

  /** Open the same authorized picker from this page or Find. */
  async startSession(): Promise<void> {
    if (this.starting || this.runners || !this.canStartSession) return;
    this.runnerRead = new AbortController();
    const { signal } = this.runnerRead;
    this.starting = true;
    this.runnerError = '';
    const { cache } = this.session;
    try {
      const runners = (await getRunners('sessions', signal)).filter(
        (r) => !r.ephemeral
      );
      if (
        signal.aborted ||
        !this.isConnected ||
        cache !== this.session.cache ||
        !this.canStartSession
      )
        return;
      if (runners.length) this.runners = runners;
      else
        this.runnerError =
          'No runner is registered. Choose a managed agent in Agents.';
    } catch {
      if (signal.aborted || cache.disposed) return;
      this.runnerError = 'Could not load runners. Try New session again.';
    } finally {
      if (!signal.aborted) this.starting = false;
    }
    if (this.runnerError) void this.focusRunnerError();
  }

  /**
   * When the dialog cannot open, the reason takes focus so a keyboard or
   * screen reader user is not left on the page body (button or address).
   */
  private async focusRunnerError(): Promise<void> {
    await this.updateComplete;
    if (!this.isConnected || !this.runnerError) return;
    this.renderRoot.querySelector<HTMLElement>('.runner-error')?.focus();
  }

  private async closeRunnerDialog(): Promise<void> {
    this.runners = undefined;
    await this.updateComplete;
    if (!this.isConnected || !this.allowed) return;
    this.renderRoot.querySelector<HTMLButtonElement>('.new-session')?.focus();
  }

  private renderCount(): unknown {
    const pager = this.pager;
    if (!pager?.count || !pager.ready || !this.rows.length || this.missing)
      return nothing;
    const { matched, total } = pager.count;
    const suffix =
      matched === total
        ? 'sessions'
        : 'matches · ' + total.toLocaleString() + ' total';
    const nested = this.nested;
    const inside = nested
      ? ` · ${nested.toLocaleString()} ${nested === 1 ? 'subagent' : 'subagents'} inside`
      : '';
    return `${this.rows.length.toLocaleString()} of ${matched.toLocaleString()} ${suffix}${inside}`;
  }

  private renderBody(): unknown {
    const pager = this.pager;
    const filters = this.criteria.filters;
    if (this.missing)
      return html`<p role="alert">
        This view is no longer available.
        <button @click=${() => this.select({ criteria: all })}>
          All sessions
        </button>
      </p>`;
    const error = pager?.pageFailed || pager?.countFailed;
    const age = pager?.staleSince;
    const rows = pager?.ready ? this.rows : this.previous;
    const empty = pager?.ready && !rows.length;
    const filtered =
      this.criteria.query.trim() ||
      chips(filters).some(([key]) => key !== 'sort');
    return html`
      ${
        error
          ? html`<div role="alert">
              ${pager.pageFailed ? (this.saved ? 'View saved. Results unavailable.' : 'Sessions did not load.') : 'The session count did not load.'}
              ${age ? 'Showing results saved ' + formatRelativeTime(new Date(age).toISOString()) + '.' : nothing}
              ${!age && this.previous.length ? 'Showing previous results.' : nothing}
              <button @click=${() => pager.retry()}>Retry</button>
            </div>`
          : nothing
      }
      ${this.partial ? html`<p role="status">Only names matched. Transcript search is unavailable.</p>` : nothing}
      ${
        empty
          ? html`<div class="empty">
              ${
                filtered
                  ? html`No sessions match these filters.
                      <button @click=${() => this.change({ version: 2 }, '')}>
                        Clear filters
                      </button>`
                  : html`Sessions show what agents do and what they cost.
                    ${hasPermission(this.session.permissions, 'view_agents') ? html`<a href="/console/agents">Open Agents</a>` : nothing}`
              }
            </div>`
          : !rows.length && pager?.pageFailed
            ? nothing
            : html`<session-table
                .account=${this.session.cache.scope.account}
                .sort=${filters.sort || 'live'}
                .confirmed=${this.confirmed && !error && !pager?.loading}
                .checking=${!error && !!pager?.loading}
                .costs=${hasPermission(this.session.permissions, 'view_cost')}
                .warm=${this.warm}
                .rows=${rows}
                .count=${pager?.count}
                .loading=${!pager?.ready && !rows.length}
                .more=${!!pager?.hasMore}
                .fetching=${!!pager?.loading}
                @load-more=${() => pager?.loadMore()}
                @sort-change=${(e: CustomEvent) => this.change({ ...filters, sort: e.detail })}
                @session-details=${(e: CustomEvent<SessionRow>) => this.dialogs.show('details', e.detail)}
              ></session-table>`
      }
    `;
  }

  render(): unknown {
    if (!this.allowed)
      return html`<div class="page-top">
          <header class="page-head"><h1 tabindex="-1">Sessions</h1></header>
        </div>
        <p role="alert">
          This account has not given you session visibility. Ask an admin for
          access.
        </p>`;
    const filters = this.criteria.filters;
    const active = chips(filters, this.rows);
    const text = !!this.criteria.query.trim();
    const busy = !this.pager?.ready && !this.pager?.pageFailed;
    return html`
      <div class="page-top">
        <header class="page-head">
          <div>
            <h1 tabindex="-1">Sessions</h1>
            <div class="page-state">${sessionsShape.state}</div>
          </div>
          <div class="page-actions">
            ${
              this.canStartSession
                ? html`<button
                    class="new-session"
                    @click=${this.startSession}
                    aria-disabled=${this.starting ? 'true' : 'false'}
                  >
                    ${this.starting ? 'Loading runners…' : 'New session'}
                  </button>`
                : nothing
            }
            <a class="button" href="/console/sessions/worker-results"
              >Worker results</a
            >
            <button @click=${() => this.dialogs.show('save')}>Save view</button>
          </div>
        </header>
      </div>
      ${
        this.runnerError
          ? html`<p class="runner-error" role="alert" tabindex="-1">
              ${this.runnerError}
            </p>`
          : nothing
      }
      <div class="toolbar page-bar">
        <label class="search"
          ><sl-icon name="search"></sl-icon>
          <input
            type="search"
            aria-label="Find a session or turn"
            placeholder="Find a session or turn"
            maxlength="512"
            .value=${this.criteria.query}
            @input=${this.find}
          />
        </label>
        <button @click=${() => this.dialogs.show('filters')}>
          <sl-icon name="funnel"></sl-icon>Filters
        </button>
        ${pinControl('sessions', { ...filters, version: undefined, sort: filters.sort || 'live' })}
        <button @click=${() => this.dialogs.show('views')}>
          Saved views <sl-icon name="chevron-down"></sl-icon>
        </button>
        ${this.newer ? html`<button @click=${() => this.load()}>Refresh</button>` : nothing}
        <span class="meta count" data-skeleton-count role="status"
          >${this.pending ? 'Searching…' : this.renderCount()}</span
        >
      </div>
      ${
        active.length || text || this.selected
          ? html`<div class="actions chips">
              ${active.map(
                ([key, label]) =>
                  html`<button
                    class="remove"
                    aria-label=${'Remove ' + label}
                    @click=${() => this.change({ ...filters, [key]: undefined })}
                  >
                    <span>${label} <sl-icon name="x"></sl-icon></span>
                  </button>`
              )}
              ${
                this.selected
                  ? html`<button
                        class="link"
                        @click=${() => this.select({ view: this.selected, criteria: viewCriteria(this.selected!) })}
                      >
                        ${this.selected.name}
                      </button>
                      <span class="meta"
                        >${this.selected.visibility === 'private' ? 'Private view' : 'Shared view'}${this.modified ? ' · Changed' : ''}</span
                      >
                      ${this.modified && this.selected.owned_by_caller ? html`<button @click=${() => this.dialogs.show('update')}>Update view</button>` : nothing}`
                  : nothing
              }
              ${(active.length || text) && this.pager?.rows.length ? html`<button class="link" @click=${() => this.change({ version: 2 }, '')}>Clear filters</button>` : nothing}
              ${
                text
                  ? html`<button @click=${() => this.dialogs.show('matches')}>
                        Ranked matches
                      </button>
                      <button @click=${() => this.dialogs.show('share')}>
                        Share search words
                      </button>`
                  : nothing
              }
            </div>`
          : nothing
      }
      <section aria-busy=${busy}>${this.renderBody()}</section>
      ${keyed(
        this.session.cache,
        html`<session-views
          .session=${this.session}
          .confirmed=${this.confirmed && !this.pager?.loading && !this.pager?.pageFailed && !this.pager?.countFailed}
          .checking=${!!this.pager?.loading && !this.pager.pageFailed}
          .criteria=${this.criteria}
          .selected=${this.selected}
          .rows=${this.rows}
          @view-selected=${(e: CustomEvent<ViewSelection>) => this.select(e.detail)}
          @view-renamed=${(e: CustomEvent<SavedSessionView>) => {
            if (this.selected?.id === e.detail.id) this.selected = e.detail;
          }}
          @filters-applied=${(e: CustomEvent<SessionViewFilters>) => this.change(e.detail)}
          @search-settings-changed=${() => {
            if (this.criteria.query.trim()) this.load();
          }}
        ></session-views>`
      )}
      ${
        this.runners && this.canStartSession
          ? html`<new-runner-session-dialog
              collection
              open
              .runners=${this.runners}
              @runner-session-dialog-hide=${this.closeRunnerDialog}
              @runner-session-started=${(e: CustomEvent<RunnerSessionStarted>) => Router.go(sessionHref(e.detail.session_id))}
            ></new-runner-session-dialog>`
          : nothing
      }
    `;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    sessionControls,
    css`
      :host {
        display: block;
        min-width: 0;
        -webkit-font-smoothing: antialiased;
      }
      .toolbar,
      .actions,
      .search,
      .remove span {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-wrap: wrap;
      }
      .page-top,
      .toolbar,
      .chips {
        margin-bottom: 16px;
      }
      .meta {
        line-height: 20px;
      }
      .count {
        margin-left: auto;
        min-width: 9rem;
        min-height: 20px;
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .search {
        gap: 10px;
        padding: 0 10px;
        box-sizing: border-box;
        flex: 0 1 397px;
        flex-wrap: nowrap;
        color: var(--console-meta-color);
        min-width: 0;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
      }
      .search:focus-within {
        outline: 2px solid var(--console-action);
      }
      .search input {
        padding: 0;
        outline: none;
        border: none;
        background: transparent;
        min-height: var(--hit);
      }
      input::placeholder {
        color: var(--console-meta-color);
      }
      .remove {
        background: none;
        border: none;
        padding: 0;
      }
      .remove span {
        border-radius: var(--sl-border-radius-pill);
        background: var(--console-hairline);
        padding: 2px 8px;
        overflow-wrap: anywhere;
        gap: 4px;
      }
      .empty {
        text-align: center;
        padding: 24px 12px;
        background: var(--console-surface);
        border-radius: var(--console-card-radius);
      }
      .empty button,
      .empty a {
        margin-left: 8px;
      }
      [role='alert'] {
        margin-bottom: 12px;
      }
      @media (max-width: 1199px) {
        .search {
          flex: 1 1 180px;
        }
      }
      @media (max-width: 767px) {
        .search,
        .count {
          flex-basis: 100%;
        }
        .count {
          text-align: left;
        }
        .actions button,
        .actions a {
          padding-inline: 10px;
        }
      }
    `,
    pageFrameStyles,
  ];
}
