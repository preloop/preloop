import { readPinOptions, pinControl } from '../../components/pin-view';
import { listPin, readPins, watchPins } from '../../console-pins';
import type { ConsoleReadCache } from '../../console-read-cache';
import { consoleHref } from '../../console-route-aliases';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../../console-session';
import { hasPermission } from '../../permissions';
import { getNavigation } from '../../utils/console-preferences';
import { pullRequestLink } from '../../utils/pull-request-link';
import { openSessionWindow, sessionHref } from '../../utils/session-window';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../components/view-header';
import { fetchWithAuth, onUserProfileRead } from '../../api';
import { REST_API_PREFIX } from '../../api-path';

const labels = {
  exceptions: 'Exceptions',
  needs_owner: 'Needs owner',
  failed: 'Failed',
  ended_without_outcome: 'Ended without outcome',
  clean: 'Clean',
  stopped: 'Stopped',
};
const pageSize = 20;

interface WorkerNode {
  id: string;
  parent_session_id?: string | null;
  spawn_id?: string | null;
  spawned_at?: string | null;
  alias?: string | null;
  task?: string | null;
  supervision_state?: string | null;
  stop_reason?: string | null;
  exited: boolean;
  exit_code?: number | null;
  exit_signal?: number | null;
  /** Set while the result waits in the reader's Inbox. */
  inbox_item_id?: string | null;
  outcome?: {
    state: 'clean' | 'needs_owner' | 'failed';
    summary?: string | null;
    question?: string | null;
    pull_requests: string[];
  } | null;
}

function resultState(row: WorkerNode): keyof typeof labels | null {
  if (row.supervision_state === 'stopped') return 'stopped';
  if (row.outcome) return row.outcome.state;
  if (row.supervision_state === 'failed') return 'failed';
  return row.exited ? 'ended_without_outcome' : null;
}

@customElement('worker-summary')
class WorkerSummary extends LitElement {
  @property() text = '';
  @state() private expanded = false;
  @state() private clipped = false;
  private observer = new ResizeObserver(() => this.measure());

  static styles = css`
    :host {
      display: block;
      margin-top: 10px;
    }
    p {
      margin: 0;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
    .preview {
      display: -webkit-box;
      -webkit-box-orient: vertical;
      -webkit-line-clamp: 3;
      overflow: hidden;
    }
    button {
      font: inherit;
      color: var(--sl-color-primary-700);
      background: none;
      border: none;
      padding: 6px 0;
      cursor: pointer;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    this.observer.observe(this);
  }

  disconnectedCallback(): void {
    this.observer.disconnect();
    super.disconnectedCallback();
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (changed.has('text')) this.expanded = false;
  }

  protected updated(): void {
    this.measure();
  }

  private measure(): void {
    const p = this.renderRoot.querySelector('p');
    if (p && !this.expanded) this.clipped = p.scrollHeight > p.clientHeight + 1;
  }

  protected render() {
    return html`<p
        id="summary"
        class=${this.expanded ? '' : 'preview'}
        .textContent=${this.text}
      ></p>
      ${this.clipped ? html`<button type="button" aria-controls="summary" aria-expanded=${String(this.expanded)} @click=${() => (this.expanded = !this.expanded)}>${this.expanded ? 'Collapse summary' : 'Show full summary'}</button>` : nothing}`;
  }
}

@customElement('worker-results-view')
export class WorkerResultsView extends LitElement {
  @property() sessionId = '';
  @property() spawnId: string | null = null;
  @property() supervision?: string | null;
  @state() private filter = '';
  /** Task or alias search, new console only. */
  @state() private search = '';
  /** Narrow to one parent session (`?parent=`). */
  @state() private parent = '';
  /** A failed count is optional. A refused count rules out a pin. */
  @state() private counts:
    Record<string, number> | 'pending' | 'denied' | null = null;
  @state() private offset = 0;
  @state() private rows: WorkerNode[] = [];
  @state() private more = false;
  @state() private loading = false;
  @state() private error: 'denied' | 'failed' | null = null;
  private sequence = 0;
  private scope?: ConsoleReadCache;
  private stopPins?: () => void;
  private stopProfile?: () => void;
  private classicWithdrawn = false;

  static styles = css`
    :host {
      display: block;
      min-width: 0;
      font: inherit;
    }
    :host([hidden]) {
      display: none;
    }
    section {
      max-width: 1080px;
      margin: auto;
    }
    :host([data-enhanced]) section {
      max-width: none;
    }
    nav,
    header,
    footer {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
    }
    nav {
      margin-block: 16px;
    }
    article {
      border: 1px solid var(--sl-color-neutral-200);
      border-left: 4px solid var(--accent);
      border-radius: 8px;
      padding: 16px;
      margin-bottom: 12px;
      overflow-wrap: anywhere;
      --accent: var(--sl-color-neutral-700);
    }
    [data-state='needs_owner'],
    [data-state='ended_without_outcome'] {
      --accent: var(--sl-color-warning-700);
    }
    [data-state='failed'] {
      --accent: var(--sl-color-danger-700);
    }
    [data-state='clean'] {
      --accent: var(--sl-color-success-700);
    }
    strong {
      color: var(--accent);
    }
    time,
    small {
      color: var(--sl-color-neutral-700);
      font-size: 0.875rem;
    }
    time {
      margin-inline-start: auto;
    }
    p {
      margin: 10px 0 0;
      white-space: pre-wrap;
    }
    a {
      color: var(--sl-color-primary-700);
    }
    footer {
      margin-top: 12px;
      font-size: 0.875rem;
    }
    .search {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      margin-top: 12px;
    }
    .search select {
      min-height: 32px;
      font: inherit;
      padding: 4px 8px;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 6px;
      background: transparent;
      color: inherit;
    }
    .search input {
      flex: 1 1 240px;
      min-height: 32px;
      font: inherit;
      padding: 4px 8px;
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 6px;
      background: transparent;
      color: inherit;
    }
    .chip {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 0.875rem;
    }
    .chip button {
      font: inherit;
      background: none;
      border: none;
      color: inherit;
      cursor: pointer;
      min-width: 32px;
      min-height: 32px;
    }
    :host([data-enhanced]) .search :is(input, select) {
      height: 32px;
      font-size: var(--console-text-meta);
    }
    @media (max-width: 767px), (pointer: coarse) {
      :host([data-enhanced]) .search :is(input, select) {
        height: 44px;
      }
      .search input,
      .search select,
      .chip button {
        min-height: 44px;
      }
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    const params = new URLSearchParams(location.search);
    if (this.enhanced) this.filter = readPinOptions('workers').result || '';
    const parent = params.get('parent') ?? '';
    if (/^[\da-f-]{36}$/i.test(parent)) this.parent = parent;
    // Classic may have a verified reader without a preferences cache.
    // Only an accepted profile change can withdraw or restore its list.
    if (!this.sessionId) {
      this.stopProfile = onUserProfileRead((profile) => {
        if (this.sessionId || this.enhanced || !matchesConsoleReader(profile))
          return;
        const denied = !hasPermission(
          profile.permissions,
          'view_runtime_sessions'
        );
        if (denied === this.classicWithdrawn) return;
        this.classicWithdrawn = denied;
        void this.load();
      });
    }
    if (this.hasUpdated) this.requestUpdate();
  }

  disconnectedCallback(): void {
    clearTimeout(this.searchTimer);
    if (this.scope) this.sequence++;
    this.stopProfile?.();
    this.stopPins?.();
    this.scope = undefined;
    super.disconnectedCallback();
  }

  private get enhanced(): boolean {
    return !this.sessionId && !!currentConsoleSession()?.enabled;
  }

  private get canReadSessions(): boolean {
    if (!this.enhanced) return !this.classicWithdrawn;
    return hasPermission(
      currentConsoleSession()?.permissions,
      'view_runtime_sessions'
    );
  }

  private async loadCounts(sequence: number): Promise<void> {
    if (!this.enhanced) return;
    this.counts = 'pending';
    const query = new URLSearchParams();
    if (this.search.trim()) query.set('q', this.search.trim());
    if (this.parent) query.set('parent', this.parent);
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/runtime-sessions/workers/results/counts?${query}`,
        { cache: 'no-store' }
      );
      if (sequence !== this.sequence) return;
      if (response.status === 403) {
        this.counts = 'denied';
        return;
      }
      if (!response.ok) throw new Error();
      const data = (await response.json()) as {
        counts: Record<string, number>;
      };
      if (sequence === this.sequence) this.counts = data.counts;
    } catch {
      if (sequence === this.sequence) this.counts = null;
    }
  }

  protected willUpdate(changed: PropertyValues<this>): void {
    if (!this.isConnected) return;
    const frame = currentConsoleSession();
    const scope = !this.sessionId && frame?.enabled ? frame.cache : undefined;
    const newScope = this.scope !== scope;
    if (newScope) {
      // The shell can replace the reader's grants without remounting this page.
      clearTimeout(this.searchTimer);
      this.stopPins?.();
      this.scope = scope;
      this.counts = null;
      this.stopPins =
        scope && this.canReadSessions
          ? watchPins(() => this.requestUpdate())
          : undefined;
      if (!frame && !this.sessionId) {
        this.sequence++;
        this.rows = [];
        this.more = false;
        this.loading = true;
        this.error = null;
        return;
      }
    }
    if (
      newScope ||
      changed.has('sessionId') ||
      changed.has('spawnId') ||
      changed.has('supervision')
    )
      void this.load();
  }

  private async load(offset = 0): Promise<void> {
    const sequence = ++this.sequence;
    this.offset = offset;
    this.loading = true;
    this.error = null;
    this.rows = [];
    this.more = false;
    if (!this.sessionId && !this.canReadSessions) {
      this.error = 'denied';
      this.loading = false;
      this.counts = null;
      return;
    }
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String(offset),
    });
    if (this.filter) query.set('result', this.filter);
    if (this.enhanced) {
      if (this.search.trim()) query.set('q', this.search.trim());
      if (this.parent) query.set('parent', this.parent);
      if (!offset || this.counts === 'pending') void this.loadCounts(sequence);
    }
    // One worker by spawn id, without reading the parent's whole tree.
    const path =
      this.sessionId && this.spawnId
        ? `workers/spawns/${encodeURIComponent(this.spawnId)}`
        : this.sessionId
          ? `${encodeURIComponent(this.sessionId)}/tree`
          : `workers/results?${query}`;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/runtime-sessions/${path}`,
        this.sessionId ? undefined : { cache: 'no-store' }
      );
      if (sequence !== this.sequence) return;
      if (!this.sessionId && response.status === 403) {
        this.error = 'denied';
        return;
      }
      if (this.sessionId && this.spawnId && response.status === 404) {
        return;
      }
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (sequence !== this.sequence) return;
      if (this.sessionId) {
        const nodes = Array.isArray(data) ? data : [data];
        const node = (nodes as WorkerNode[]).find((row) =>
          this.spawnId !== null
            ? row.spawn_id === this.spawnId &&
              // Alerts open the worker's own session; a worker that never
              // registered has none and is shown under its parent.
              (row.id === this.sessionId ||
                (row.parent_session_id === this.sessionId &&
                  row.id === row.spawn_id))
            : row.id === this.sessionId && row.spawn_id
        );
        if (node && resultState(node)) this.rows = [node];
      } else {
        this.rows = data.items;
        this.more = data.has_more;
      }
    } catch {
      if (sequence === this.sequence) this.error = 'failed';
    } finally {
      if (sequence === this.sequence) this.loading = false;
    }
  }

  /** Open in window beside a linked session, in the new console only. */
  private windowLink(id: string, name: string) {
    const frame = currentConsoleSession();
    if (!frame?.enabled) return nothing;
    return html` <a
      data-session-window
      href=${sessionHref(id, null, true)}
      aria-label=${'Open ' + name + ' in window'}
      @click=${(event: MouseEvent) =>
        openSessionWindow(event, frame.cache.scope.account, id)}
      >Open in window</a
    >`;
  }

  /** The waiting Inbox item of this result. Classic has no unified Inbox. */
  private inboxLink(row: WorkerNode) {
    if (!row.inbox_item_id || !currentConsoleSession()?.enabled) return nothing;
    const question = row.supervision_state === 'needs_owner';
    const params = new URLSearchParams({
      kind: question ? 'questions' : 'failures',
      q: row.inbox_item_id,
      item: row.inbox_item_id,
    });
    return html`<a data-inbox href=${`/console/inbox?${params}`}
      >${question ? 'Answer in Inbox' : 'Open in Inbox'}</a
    >`;
  }

  /** On one session's page, the way to the session that started it. */
  private parentLink(row: WorkerNode) {
    const parent = row.parent_session_id;
    if (!this.sessionId || !parent || parent === this.sessionId) return nothing;
    return html`<a
      data-parent
      href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(parent)}`)}
      >Open parent session</a
    >`;
  }

  private card(row: WorkerNode) {
    const status = resultState(row);
    if (!status) return nothing;
    const unclaimed = row.id === row.spawn_id;
    const target = unclaimed ? row.parent_session_id : row.id;
    const suffix = unclaimed ? `?spawn_id=${encodeURIComponent(row.id)}` : '';
    const outcome = row.outcome;
    return html`<article data-state=${status}>
      <header>
        <strong>${labels[status]}</strong>
        <b>${row.task || row.alias}</b>
        ${row.task && row.alias ? html`<small>${row.alias}</small>` : nothing}
        ${row.spawned_at ? html`<time datetime=${row.spawned_at}>Started ${new Date(row.spawned_at).toLocaleString()}</time>` : nothing}
      </header>
      ${outcome?.question ? html`<p><b>${outcome.question}</b></p>` : nothing}
      ${outcome?.summary ? html`<worker-summary .text=${outcome.summary}></worker-summary>` : nothing}
      ${row.stop_reason ? html`<p>Stop reason: ${row.stop_reason}</p>` : nothing}
      ${!outcome && status !== 'stopped' ? html`<p>No outcome was declared.</p>` : nothing}
      <footer>
        ${this.sessionId ? html`<a href=${consoleHref('/console/worker-results')}>Worker results</a>` : target ? html`<a href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(target)}${suffix}`)}>${unclaimed ? 'Open parent session' : 'Open session'}</a>${this.windowLink(target, row.task || row.alias || 'session')}` : 'Session unavailable'}
        ${this.parentLink(row)}${this.inboxLink(row)}
        ${outcome?.pull_requests.map(pullRequestLink)}
        ${row.exit_code != null ? html`<small>Exit code ${row.exit_code}</small>` : nothing}
        ${row.exit_signal != null ? html`<small>Signal ${row.exit_signal}</small>` : nothing}
      </footer>
    </article>`;
  }

  private countFor(key: string): string {
    if (
      !this.counts ||
      typeof this.counts === 'string' ||
      this.error === 'denied'
    )
      return '';
    const total = this.counts[key || 'all'] ?? 0;
    return ' · ' + total.toLocaleString();
  }

  private searchTimer?: number;

  private renderPin() {
    if (
      this.loading ||
      !this.canReadSessions ||
      this.error === 'denied' ||
      this.counts === 'pending' ||
      this.counts === 'denied' ||
      !getNavigation()?.children.sessions?.includes('sessions')
    )
      return nothing;

    const selection = { result: this.filter, parent: this.parent };
    // A parent reference requires a visible result, independent of the
    // selected outcome. A general view can be empty. A returned personal
    // shortcut can still be removed during a transient list failure.
    const visibleParent =
      (this.counts?.all ?? 0) > 0 ||
      this.rows.some((row) => row.parent_session_id === this.parent);
    if (this.error || (this.parent && !visibleParent)) {
      const id = listPin('workers', selection)?.id;
      if (!readPins().some((pin) => pin.id === id)) return nothing;
    }
    return pinControl('workers', selection);
  }

  private renderSearch() {
    return html`<div class="search" role="search">
      <input
        type="search"
        aria-label="Search task or alias"
        placeholder="Search task or alias"
        .value=${this.search}
        @input=${(event: Event) => {
          this.search = (event.target as HTMLInputElement).value;
          clearTimeout(this.searchTimer);
          this.searchTimer = window.setTimeout(() => void this.load(), 250);
        }}
      />
      <select
        aria-label="Results"
        .value=${this.filter}
        @change=${(event: Event) => {
          this.filter = (event.target as HTMLSelectElement).value;
          void this.load();
        }}
      >
        ${Object.entries({ '': 'All results', ...labels }).map(
          ([key, label]) =>
            html`<option value=${key} ?selected=${key === this.filter}>
              ${label}${this.countFor(key)}
            </option>`
        )}
      </select>
      ${this.renderPin()}
      ${
        this.parent
          ? html`<span class="chip" data-testid="parent-chip"
              >Parent ${this.parent.slice(0, 8)}
              <button
                type="button"
                aria-label="Remove parent filter"
                @click=${() => {
                  this.parent = '';
                  const url = new URL(location.href);
                  url.searchParams.delete('parent');
                  history.replaceState(history.state, '', url);
                  void this.load();
                }}
              >
                ×
              </button></span
            >`
          : nothing
      }
    </div>`;
  }

  private renderResults() {
    if (this.error === 'denied') {
      const message =
        'You cannot read these sessions. Ask an admin for access.';
      return html`<p role="alert">${message}</p>`;
    }
    if (this.error) {
      return html`<p role="alert">
        Worker results unavailable.
        <sl-button size="small" @click=${() => void this.load(this.offset)}
          >Try again</sl-button
        >
      </p>`;
    }
    if (this.loading) return html`<p role="status">Loading worker results…</p>`;
    if (this.rows.length) return this.rows.map((row) => this.card(row));
    return html`<p role="status">
      ${
        this.sessionId
          ? 'Worker result not found in this session.'
          : 'No matching worker results.'
      }
    </p>`;
  }

  protected render() {
    const detail = Boolean(this.sessionId);
    this.toggleAttribute('data-enhanced', this.enhanced && !detail);
    this.hidden = detail && !this.spawnId && !this.rows.length && !this.error;
    return html`<section aria-label="Worker results">
      ${
        detail
          ? nothing
          : html` <view-header
                headerText="Worker results"
                description=${
                  this.enhanced
                    ? 'See what workers reported, newest first.'
                    : 'Recent supervised workers, newest first.'
                }
              >
                <sl-button
                  slot="main-column"
                  size="small"
                  href=${consoleHref('/console/runtime-sessions')}
                  >Sessions</sl-button
                >
              </view-header>
              ${
                this.enhanced
                  ? this.renderSearch()
                  : html`<nav aria-label="Filter results">
                      ${Object.entries({ '': 'All', ...labels }).map(
                        ([key, label]) =>
                          html`<sl-button
                            size="small"
                            variant=${key === this.filter ? 'primary' : 'default'}
                            aria-pressed=${key === this.filter}
                            @click=${() => {
                              this.filter = key;
                              void this.load();
                            }}
                            >${label}${this.countFor(key)}</sl-button
                          >`
                      )}
                    </nav>`
              }`
      }
      ${this.renderResults()}
      ${
        !detail && (this.more || this.offset)
          ? html`<nav aria-label="Result pages">
              <sl-button
                ?disabled=${!this.offset || this.loading}
                @click=${() => void this.load(this.offset - pageSize)}
                >Previous</sl-button
              >
              Page ${this.offset / pageSize + 1}
              <sl-button
                ?disabled=${!this.more || this.loading}
                @click=${() => void this.load(this.offset + pageSize)}
                >Next</sl-button
              >
            </nav>`
          : nothing
      }
    </section>`;
  }
}
