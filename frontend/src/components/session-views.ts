import { consoleDialogMotion } from '../console-transition';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { findRuntimeSessions, getAccountAgents, getEntitlements } from '../api';
import type { ConsoleSession } from '../console-session';
import { readStatus } from '../console-read-cache';
import { hasPermission } from '../permissions';
import { formatRelativeTime } from '../utils/date';
import {
  readSessionFacts,
  sessionViews,
  type SavedSessionView,
  type SessionRow,
  type SessionViewFilters,
} from '../session-reader-api';
import { renameSessionView } from '../session-reader-data';
import type {
  AccountRuntimeSessionListResponse,
  SessionSearchResponse,
} from '../types';
import {
  chips,
  criteriaLink,
  sortLabels,
  viewCriteria,
  type Criteria,
} from '../views/authed/session-criteria';
import { SessionViewAccess } from './session-view-access';
import { filterFields } from './session-filters';
import './session-embedding-settings';
import { rankedMatches, sessionFacts } from './session-facts';
import consoleStyles from '../styles/console-styles.css?inline';
import { sessionControls } from '../styles/session-controls';

const titles = {
  filters: 'Filter sessions',
  views: 'Saved views',
  save: 'Save view',
  edit: 'Edit view',
  update: 'Update view',
  delete: 'Delete view',
  share: 'Share search words',
  details: 'Session details',
  matches: 'Ranked matches',
  search: 'Semantic search',
};
type Panel = keyof typeof titles;
export interface ViewSelection {
  criteria: Criteria;
  view?: SavedSessionView;
  saved?: boolean;
}

@customElement('session-views')
export class SessionViews extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @property({ attribute: false }) criteria!: Criteria;
  @property({ attribute: false }) selected?: SavedSessionView;
  @property({ attribute: false }) rows: SessionRow[] = [];
  @property({ type: Boolean }) confirmed = false;
  @state() private panel?: Panel;
  @state() private error = '';
  @state() private loading = false;
  @state() private writing = false;
  @state() private name = '';
  @state() private shared = false;
  @state() private draft: SessionViewFilters = { version: 2 };
  /** The panel the semantic search setting was opened from, with its draft,
   * so Back returns there without losing unapplied filters. */
  @state() private back?: { panel: Panel; draft: SessionViewFilters };
  @state() private premium = true;
  @state() private agents = new Map<string, string>();
  @state() private workspaces = new Map<string, string>();
  @state() private views: SavedSessionView[] = [];
  @state() private total = 0;
  @state() private offset = 0;
  @state() private extra?: AccountRuntimeSessionListResponse;
  @state() private ranked?: SessionSearchResponse;
  private editing?: SavedSessionView;
  private row?: SessionRow;
  private read?: AbortController;
  private readonly access = new SessionViewAccess(() => this.requestUpdate());

  protected willUpdate(changed: PropertyValues): void {
    const previous = changed.get('session') as ConsoleSession | undefined;
    if (previous && previous.cache !== this.session.cache) {
      this.dialog.close();
      this.clear();
    }
    const editing = this.panel === 'edit' ? this.editing : undefined;
    const preview =
      this.shared &&
      (this.panel === 'save' ||
        this.panel === 'update' ||
        this.panel === 'edit') &&
      this.session.enabled &&
      this.can('view_runtime_sessions') &&
      this.can('share_session_searches') &&
      this.can('view_users') &&
      (!this.editing || this.editing.owned_by_caller);
    this.access.update(
      this.session.cache,
      preview
        ? {
            saved_search_id: this.editing?.id,
            draft: {
              name: this.name.trim(),
              query: this.definition.query.trim(),
              filters: { ...this.definition.filters },
              mode: editing?.mode,
              visibility: 'account',
            },
          }
        : undefined
    );
  }

  private get dialog(): HTMLDialogElement {
    return this.renderRoot.querySelector('dialog')!;
  }
  private can(permission: string): boolean {
    return hasPermission(this.session.permissions, permission);
  }
  private get scoped(): boolean {
    const { state, can_continue } = this.criteria.filters;
    return !!can_continue || state === 'idle' || state === 'live';
  }

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  private clear(): void {
    this.access.clear();
    this.read?.abort();
    this.editing = undefined;
    this.panel = undefined;
    this.views = [];
    this.row = this.extra = this.ranked = undefined;
    this.name = this.error = '';
    this.agents = new Map();
    this.workspaces = new Map();
    this.draft = { version: 2 };
  }

  async show(
    panel: Panel,
    row?: SessionRow,
    view?: SavedSessionView
  ): Promise<void> {
    if (this.writing || this.session.cache.disposed) return;
    this.clear();
    this.panel = panel;
    this.row = row;
    this.offset = this.total = 0;
    this.loading = false;
    this.back = undefined;
    this.draft = { ...this.criteria.filters };
    this.editing = view ?? (panel === 'update' ? this.selected : undefined);
    this.shared = this.editing?.visibility === 'account';
    this.name = this.editing?.name ?? '';
    if (
      panel === 'views' ||
      panel === 'matches' ||
      panel === 'filters' ||
      panel === 'details'
    )
      void this.load();
    await this.updateComplete;
    if (!this.isConnected || this.panel !== panel) return;
    if (!this.dialog.open) this.dialog.showModal();
    this.renderRoot.querySelector('.body')?.scrollTo(0, 0);
    (
      this.renderRoot.querySelector<HTMLElement>(
        'input[name=name],.body button,.body input'
      ) ?? this.renderRoot.querySelector('h2')
    )?.focus();
  }

  /** The collection projection omits workspace names. Ask for one authorized
   * page on filter intent only, without reading any runner inventory. */
  private async workspaceOptions(signal: AbortSignal): Promise<void> {
    const rows = this.rows.filter((row) => row.runtime_session_id).slice(-50);
    if (!rows.length) return;
    const ids = rows.map((row) => row.runtime_session_id!);
    const startDate = rows.map((row) => row.started_at).sort()[0];
    const result = await readSessionFacts(ids, startDate, false, signal);
    if (signal.aborted) return;
    const names = new Map<string, string>();
    for (const row of result.items) {
      const place = row.terminal_location;
      if (place && ids.includes(row.id))
        names.set(
          place.workspace_id,
          place.workspace_label || place.workspace_id
        );
    }
    this.workspaces = names;
  }

  private async load(offset = 0): Promise<void> {
    this.read?.abort();
    this.read = new AbortController();
    const { signal } = this.read;
    const cache = this.session.cache;
    this.error = '';
    this.loading = true;
    this.offset = offset;
    this.ranked = undefined;
    let savedAt: number | undefined;
    try {
      if (this.panel === 'views') {
        const request = cache.read(
          { resource: 'session.views', cursor: String(offset) },
          (s) => sessionViews.list(offset, s),
          signal
        );
        this.views = request.hit?.value.items ?? [];
        this.total = request.hit?.value.total ?? 0;
        savedAt = request.hit?.savedAt;
        const page = await request.refresh;
        if (signal.aborted) return;
        this.views = page.items;
        this.total = page.total;
      } else if (this.panel === 'filters') {
        const agents = new Map<string, string>();
        for (const row of this.rows)
          if (row.agent_id)
            agents.set(row.agent_id, row.agent_name || row.agent_id);
        if (this.draft.agent_id && !agents.has(this.draft.agent_id))
          agents.set(this.draft.agent_id, this.draft.agent_id);
        this.agents = agents;
        if (!offset)
          void this.workspaceOptions(signal).catch((error) => {
            if (!signal.aborted && [401, 403].includes(readStatus(error) ?? 0))
              cache.dispose();
            /* Manual entry remains available. */
          });
        void getEntitlements()
          .then((value) => {
            if (!signal.aborted) this.premium = value.premium;
          })
          .catch(() => undefined);
        if (this.can('view_agents')) {
          const page = await getAccountAgents({ limit: 50, offset });
          if (signal.aborted) return;
          for (const agent of page.items)
            agents.set(agent.id, agent.display_name);
          this.total = page.total;
          this.agents = new Map(agents);
        }
      } else if (this.panel === 'details' && this.row?.runtime_session_id) {
        const { runtime_session_id: id, started_at } = this.row;
        const request = cache.read(
          { resource: 'session.facts', filters: { id } },
          (s) => readSessionFacts([id], started_at, true, s),
          signal
        );
        this.extra = request.hit?.value;
        savedAt = request.hit?.savedAt;
        const result = await request.refresh;
        if (!signal.aborted) this.extra = result;
      } else if (this.panel === 'matches') {
        const f = this.criteria.filters;
        if (this.editing) {
          const result = await sessionViews.run(
            this.editing.id,
            undefined,
            signal,
            offset
          );
          if (signal.aborted) return;
          if ('results' in result.search) this.ranked = result.search;
        } else {
          const sessionIds = this.rows.flatMap((row) =>
            row.runtime_session_id ? [row.runtime_session_id] : []
          );
          const result = await findRuntimeSessions(
            {
              query: this.criteria.query,
              agent: f.agent_id ?? undefined,
              agentKind: f.agent_kind ?? undefined,
              workspaceId: f.workspace_id ?? undefined,
              hasArtifacts: f.has_artifacts ?? undefined,
              sessionSourceType: f.source ?? undefined,
              status: f.state === 'ended' ? 'ended' : 'all',
              sessionIds: this.scoped ? sessionIds.slice(0, 500) : undefined,
              startDate: f.relative_minutes
                ? new Date(
                    Date.now() - 60000 * f.relative_minutes
                  ).toISOString()
                : (f.start_date ?? new Date(0).toISOString()),
              endDate: f.end_date ?? undefined,
              limit: 50,
              offset,
            },
            signal
          );
          if (signal.aborted) return;
          this.extra = result;
          this.ranked = result.content_search ?? undefined;
        }
        this.total = this.ranked?.total ?? 0;
        if (!this.ranked) this.error = 'Transcript search is unavailable.';
      }
    } catch (error) {
      if (signal.aborted) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) cache.dispose();
      else
        this.error =
          this.panel === 'views'
            ? 'Saved views did not load.'
            : this.panel === 'filters'
              ? 'Could not load agents.'
              : 'Additional details did not load.';
      if (savedAt)
        this.error +=
          ' Showing results saved ' +
          formatRelativeTime(new Date(savedAt).toISOString()) +
          '.';
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private select(
    criteria: Criteria,
    view?: SavedSessionView,
    saved = false
  ): void {
    this.dispatchEvent(
      new CustomEvent<ViewSelection>('view-selected', {
        detail: { criteria, view, saved },
      })
    );
    this.dialog.close();
  }

  private apply(): void {
    const f = this.draft;
    if (
      f.start_date &&
      f.end_date &&
      Date.parse(f.start_date) >= Date.parse(f.end_date)
    ) {
      this.error = 'End date must be on or after the start date.';
      return;
    }
    if (!f.start_date) delete f.start_date;
    if (!f.workspace_id?.trim()) delete f.workspace_id;
    this.dispatchEvent(new CustomEvent('filters-applied', { detail: f }));
    this.dialog.close();
  }

  private rename = (view: SavedSessionView): void => {
    if (!this.isConnected || this.session.cache.disposed) return;
    this.dispatchEvent(new CustomEvent('view-renamed', { detail: view }));
  };

  private get definition(): Criteria {
    return this.panel === 'edit' && this.editing
      ? viewCriteria(this.editing)
      : this.criteria;
  }

  private async commit(): Promise<void> {
    const view = this.editing;
    const cache = this.session.cache;
    if (
      this.writing ||
      this.access.pending ||
      cache.disposed ||
      (view && !view.owned_by_caller)
    )
      return;
    const name = this.name.trim();
    const visibility = this.shared ? 'account' : 'private';
    const changingShare = visibility !== (view?.visibility ?? 'private');
    if (this.panel !== 'delete') {
      if (!name) {
        this.error = 'Name this view.';
        return;
      }
      if (changingShare && this.shared && !this.can('share_session_searches'))
        return;
      if (
        this.panel !== 'edit' &&
        !this.criteria.query.trim() &&
        !chips(this.criteria.filters).some(([key]) => key !== 'sort')
      ) {
        this.error = 'Add search words or a filter before saving.';
        return;
      }
    }
    this.error = '';
    this.writing = true;
    try {
      const invalidate = (): void => cache.invalidate('session.views', 'home');
      if (view && this.panel === 'delete') {
        await sessionViews.remove(view.id);
        invalidate();
        if (!this.isConnected || cache.disposed) return;
        if (view.id === this.selected?.id) this.select(this.criteria);
        else this.dialog.close();
        return;
      }
      if (view && this.panel === 'edit' && !changingShare) {
        if (name !== view.name)
          await renameSessionView(view, name, this.rename);
        invalidate();
        this.dialog.close();
        return;
      }
      const criteria =
        this.panel === 'edit'
          ? {}
          : { ...this.criteria, query: this.criteria.query.trim() };
      const confirmed = view
        ? await sessionViews.update(view.id, {
            name,
            ...criteria,
            ...(changingShare ? { visibility } : {}),
          })
        : await sessionViews.create({
            ...this.criteria,
            query: this.criteria.query.trim(),
            name,
            visibility,
          });
      invalidate();
      if (!this.isConnected || cache.disposed) return;
      if (this.panel === 'edit') {
        this.rename(confirmed);
        this.dialog.close();
      } else this.select(viewCriteria(confirmed), confirmed, true);
    } catch (error) {
      if (!this.isConnected || cache.disposed) return;
      cache.invalidate('session.views');
      if (this.shared && [401, 403].includes(readStatus(error) ?? 0)) {
        cache.dispose();
        return;
      }
      this.error =
        readStatus(error) === 409
          ? 'Use a different view name.'
          : readStatus(error) === 403
            ? 'Only the author can share this view.'
            : readStatus(error) === 404
              ? 'This view is no longer available.'
              : 'Could not confirm the change. Check Saved views before trying again.';
      this.writing = false;
      await this.updateComplete;
      this.renderRoot
        .querySelector<HTMLInputElement>('input[name=name]')
        ?.focus();
    } finally {
      this.writing = false;
    }
  }

  private preview(criteria: Criteria): unknown {
    const filters = chips(criteria.filters, this.rows)
      .filter(([key]) => key !== 'sort')
      .map(([, label]) => label);
    return html`<strong>Filters</strong>
      ${criteria.query ? html`<span class="words">${criteria.query}</span>` : nothing}
      <span class="meta"
        >${filters.join(' · ') || 'All sessions'} ·
        ${sortLabels[criteria.filters.sort ?? 'live']}</span
      >`;
  }

  private form(): unknown {
    const view = this.editing;
    return html`<label
        >View name<input
          name="name"
          maxlength="120"
          .value=${this.name}
          ?disabled=${this.writing}
          @input=${(e: Event) => (this.name = (e.target as HTMLInputElement).value)}
          @keydown=${(e: KeyboardEvent) => {
            if (e.key === 'Enter' && !e.isComposing) void this.commit();
          }}
      /></label>
      ${this.panel === 'update' && view ? html`<strong>Previously saved</strong>${this.preview(viewCriteria(view))}<strong>After this change</strong>` : nothing}
      ${view && view.filters.version !== 2 ? html`<span class="words">${view.query}</span>` : this.preview(this.definition)}
      ${
        this.can('share_session_searches')
          ? html` <label class="choice"
              ><input
                type="checkbox"
                name="account"
                .checked=${this.shared}
                ?disabled=${this.writing}
                @change=${() => (this.shared = !this.shared)}
              />Share with account</label
            >`
          : view?.visibility === 'account' && this.shared
            ? html`<button @click=${() => (this.shared = false)}>
                Make private
              </button>`
            : nothing
      }
      ${
        this.shared
          ? this.access.render(this.writing)
          : html`<span class="meta">Only you can see this view.</span>`
      }
      ${this.panel === 'edit' && view ? html`<button class="link" @click=${() => this.show('delete', undefined, view)}>Delete view</button>` : nothing}`;
  }

  private pages(): unknown {
    if (this.total <= 50 && !this.offset) return nothing;
    return html`<div class="pages">
      <button
        ?disabled=${this.loading || this.offset === 0}
        @click=${() => this.load(this.offset - 50)}
      >
        Previous
      </button>
      <span class="meta"
        >${this.offset + 1}–${Math.min(this.offset + 50, this.total)} of
        ${this.total.toLocaleString()}</span
      >
      <button
        ?disabled=${this.loading || this.offset + 50 >= this.total}
        @click=${() => this.load(this.offset + 50)}
      >
        Next
      </button>
    </div>`;
  }

  /** Swap the open panel for the semantic search setting, remembering the
   * panel and its unapplied draft for Back. */
  private async openSearchSettings(): Promise<void> {
    const from = this.panel;
    const draft = { ...this.draft };
    await this.show('search');
    if (from && from !== 'search') this.back = { panel: from, draft };
  }

  private returnFromSettings = async (): Promise<void> => {
    const back = this.back;
    if (!back) return;
    await this.show(back.panel);
    this.draft = back.draft;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.search-settings')?.focus();
  };

  private body(): unknown {
    switch (this.panel) {
      case 'views':
        return html` <button
            @click=${() => this.select({ query: '', filters: { version: 2 } })}
          >
            All sessions
          </button>
          <button
            @click=${() => this.select({ query: '', filters: { version: 2, can_continue: true } })}
          >
            Can continue
          </button>
          ${this.views.map(
            (view) =>
              html`<div class="saved">
                <button
                  @click=${() => (view.filters.version === 2 ? this.select(viewCriteria(view), view) : this.show('matches', undefined, view))}
                >
                  ${view.name} ·
                  ${view.visibility === 'private' ? 'Private' : 'Shared'}
                </button>
                ${view.owned_by_caller ? html`<button aria-label=${'Edit ' + view.name} @click=${() => this.show('edit', undefined, view)}>Edit</button>` : nothing}
              </div>`
          )}
          ${!this.views.length && !this.loading && !this.error ? html`<span class="meta">Save the current filters to use them again.</span>` : nothing}
          ${this.pages()}`;
      case 'filters':
        return html` ${filterFields(
          this.draft,
          this.rows,
          this.agents,
          this.workspaces,
          this.can('view_cost'),
          (f) => (this.draft = f),
          () => void this.openSearchSettings()
        )}
        ${this.total > 50 ? html`<strong>Agents</strong>${this.pages()}` : nothing}
        ${
          !this.premium
            ? html`<button
                class="link"
                @click=${() => {
                  this.dialog.close();
                  window.dispatchEvent(
                    new CustomEvent('show-upgrade-modal', {
                      detail: {
                        feature: 'session_titles',
                        code: 'upgrade_required',
                      },
                    })
                  );
                }}
              >
                Unlock AI titles for these sessions
              </button>`
            : nothing
        }`;
      case 'edit':
      case 'save':
      case 'update':
        return this.form();
      case 'delete':
        return html`<strong>${this.name}</strong>Removes this view for its
          readers.`;
      case 'details':
        return sessionFacts(
          this.row!,
          this.extra,
          this.confirmed &&
            !this.loading &&
            !this.error &&
            this.rows.includes(this.row!) &&
            this.can('view_cost')
        );
      case 'matches':
        return html`<strong class="words"
            >${this.editing?.query ?? this.criteria.query}</strong
          >
          ${this.scoped && !this.editing ? html`<span class="meta">Ranked results cover up to 500 loaded runtime sessions.</span>` : nothing}
          ${this.ranked ? rankedMatches(this.ranked, this.rows, this.extra) : nothing}${this.pages()}
          ${
            this.ranked?.degraded?.reasons?.includes('semantic_not_enabled')
              ? html`<span class="meta"
                  >Semantic search is off for this account.
                  <button
                    class="link search-settings"
                    @click=${() => void this.openSearchSettings()}
                  >
                    Semantic search settings
                  </button></span
                >`
              : nothing
          }`;
      case 'search':
        // The existing account control, unchanged: it applies its own read
        // and manage permissions and saves only on its own Save button.
        return html`<session-embedding-settings
          explain
          @session-embedding-changed=${() =>
            this.dispatchEvent(new CustomEvent('search-settings-changed'))}
        ></session-embedding-settings>`;
      case 'share':
        return html`The copied address includes your search words.
        ${this.preview(this.criteria)}`;
      default:
        return nothing;
    }
  }

  private action(): unknown {
    switch (this.panel) {
      case 'filters':
        return html`<button class="primary" @click=${this.apply}>
          Apply filters
        </button>`;
      case 'share':
        return html`<button
          class="primary"
          @click=${async () => {
            try {
              await navigator.clipboard.writeText(
                criteriaLink(this.criteria, true)
              );
              this.dialog.close();
            } catch {
              this.error = 'Could not copy the search link.';
            }
          }}
        >
          Copy link including search text
        </button>`;
      case 'edit':
      case 'delete':
      case 'save':
      case 'update':
        return html`<button
          class="primary"
          ?disabled=${this.writing || this.access.pending}
          @click=${this.commit}
        >
          ${this.writing ? 'Saving…' : this.panel === 'edit' ? 'Save changes' : titles[this.panel]}
        </button>`;
      case 'search':
        if (this.back)
          return html`<button class="primary" @click=${this.returnFromSettings}>
            ${this.back.panel === 'filters' ? 'Back to filters' : 'Back to ' + titles[this.back.panel].toLowerCase()}
          </button>`;
        return html`<button class="primary" @click=${() => this.dialog.close()}>
          Close
        </button>`;
      default:
        return html`<button class="primary" @click=${() => this.dialog.close()}>
          Close
        </button>`;
    }
  }

  render(): unknown {
    return html`<dialog
      aria-labelledby="heading"
      @close=${() => {
        if (!this.dialog.open) this.clear();
      }}
      @cancel=${(e: Event) => {
        if (this.writing) e.preventDefault();
      }}
    >
      <header>
        <h2 tabindex="-1" id="heading">
          ${this.panel ? titles[this.panel] : ''}
        </h2>
        <button
          class="close"
          aria-label="Close dialog"
          ?disabled=${this.writing}
          @click=${() => this.dialog.close()}
        >
          <sl-icon name="x-lg"></sl-icon>
        </button>
      </header>
      <div class="body" aria-busy=${this.loading}>
        ${this.body()}
        ${this.loading && !this.views.length && !this.extra ? html`<span class="meta" role="status">Loading…</span>` : nothing}
        ${
          this.error
            ? html`<span role="alert"
                >${this.error}
                ${
                  ['filters', 'matches', 'views', 'details'].includes(
                    this.panel!
                  )
                    ? html`<button @click=${() => this.load(this.offset)}>
                        Retry
                      </button>`
                    : nothing
                }</span
              >`
            : nothing
        }
      </div>
      <footer>${this.action()}</footer>
    </dialog>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    sessionControls,
    consoleDialogMotion,
    css`
      dialog {
        padding: 0;
        box-sizing: border-box;
        left: var(--console-main-offset, 0px);
        border: 0;
        width: min(590px, 90vw);
        max-height: 90dvh;
        color: inherit;
        background: var(--console-surface-raised);
        box-shadow: var(--console-raised-shadow);
        border-radius: var(--console-card-radius);
        overflow: hidden;
      }
      dialog[open] {
        display: flex;
        flex-direction: column;
      }
      dialog::backdrop {
        background: var(--sl-overlay-background-color);
      }
      header,
      footer,
      .saved,
      .pages,
      .choice {
        display: flex;
        align-items: center;
        gap: 8px;
        justify-content: space-between;
      }
      header,
      footer {
        padding: 12px 22px;
        flex-shrink: 0;
      }
      header {
        border-bottom: 1px solid var(--console-hairline);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      .close {
        background: none;
        border: 0;
        padding: 0;
      }
      .body,
      .stack,
      .grid,
      .match a,
      label {
        display: grid;
        align-content: start;
        gap: 16px;
        min-width: 0;
        grid-template-columns: minmax(0, 1fr);
      }
      .body {
        padding: 18px 22px;
        overflow: auto;
        overscroll-behavior: contain;
        overflow-wrap: anywhere;
      }
      .body > .link,
      sl-copy-button {
        justify-self: start;
      }
      .grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
      label,
      .stack,
      .match a {
        gap: 6px;
      }
      label {
        font-weight: 500;
      }
      input,
      select {
        font-weight: 400;
      }
      .words {
        white-space: pre-wrap;
      }
      .access label {
        margin-block: var(--sl-spacing-x-small);
      }
      .access .link {
        justify-self: start;
      }
      .access-row {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-small);
        padding-block: var(--sl-spacing-x-small);
        border-top: 1px solid var(--console-hairline);
        align-items: baseline;
      }
      .access-row .meta:last-child {
        grid-column: 1 / -1;
      }
      .access-row .placeholder {
        height: 1.45em;
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px) {
        .access-row .placeholder {
          height: 2.9em;
        }
      }
      .states {
        display: flex;
        flex-wrap: wrap;
        gap: 16px;
      }
      .choice {
        justify-content: flex-start;
        min-height: var(--hit);
        cursor: pointer;
      }
      .choice input {
        margin: 0;
        width: 18px;
        height: 18px;
        min-height: 0;
        accent-color: var(--console-action);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .choice input {
          width: 44px;
          height: 44px;
        }
        sl-copy-button::part(button) {
          min-height: 44px;
        }
      }
      .saved button:first-child {
        flex: 1;
      }
      dl {
        display: grid;
        margin: 0;
        grid-template-columns: auto minmax(0, 1fr);
        gap: 8px 16px;
      }
      dt {
        color: var(--console-meta-color);
      }
      dd {
        margin: 0;
      }
      .body a {
        display: flex;
        flex-direction: column;
        justify-content: center;
        min-height: var(--hit);
      }
      footer {
        border-top: 1px solid var(--console-hairline);
        justify-content: flex-end;
      }
      @media (max-width: 767px) {
        dialog {
          inset: 0;
          width: 100%;
          height: 100dvh;
          max-height: 100dvh;
          max-width: none;
          border-radius: 0;
        }
        header,
        footer {
          padding: 10px 16px;
        }
        .body {
          padding: 16px;
          flex: 1;
        }
        .grid {
          grid-template-columns: minmax(0, 1fr);
        }
        footer {
          padding-bottom: max(10px, env(safe-area-inset-bottom));
        }
      }
    `,
  ];
}
