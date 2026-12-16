import { consoleHref } from '../../console-route-aliases';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../components/view-header';
import { fetchWithAuth } from '../../api';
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

function pullRequest(reference: string) {
  try {
    const url = new URL(reference);
    if (
      !['https:', 'http:'].includes(url.protocol) ||
      url.username ||
      url.password
    )
      return nothing;
    return html`<a href=${url.href} target="_blank" rel="noopener noreferrer"
      >${url.host}${url.pathname}</a
    >`;
  } catch {
    return nothing;
  }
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
  @state() private offset = 0;
  @state() private rows: WorkerNode[] = [];
  @state() private more = false;
  @state() private loading = false;
  @state() private error = false;
  private sequence = 0;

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
  `;

  protected willUpdate(changed: PropertyValues<this>): void {
    if (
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
    this.error = false;
    this.rows = [];
    this.more = false;
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String(offset),
    });
    if (this.filter) query.set('result', this.filter);
    const path = this.sessionId
      ? `${encodeURIComponent(this.sessionId)}/tree`
      : `workers/results?${query}`;
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/runtime-sessions/${path}`
      );
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (sequence !== this.sequence) return;
      if (this.sessionId) {
        const node = (data as WorkerNode[]).find((row) =>
          this.spawnId !== null
            ? row.spawn_id === this.spawnId &&
              row.parent_session_id === this.sessionId &&
              row.id === row.spawn_id
            : row.id === this.sessionId && row.spawn_id
        );
        if (node && resultState(node)) this.rows = [node];
      } else {
        this.rows = data.items;
        this.more = data.has_more;
      }
    } catch {
      if (sequence === this.sequence) this.error = true;
    } finally {
      if (sequence === this.sequence) this.loading = false;
    }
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
        ${this.sessionId ? html`<a href=${consoleHref('/console/worker-results')}>Worker results</a>` : target ? html`<a href=${consoleHref(`/console/runtime-sessions/${encodeURIComponent(target)}${suffix}`)}>${unclaimed ? 'Open parent session' : 'Open session'}</a>` : 'Session unavailable'}
        ${outcome?.pull_requests.map(pullRequest)}
        ${row.exit_code != null ? html`<small>Exit code ${row.exit_code}</small>` : nothing}
        ${row.exit_signal != null ? html`<small>Signal ${row.exit_signal}</small>` : nothing}
      </footer>
    </article>`;
  }

  private renderResults() {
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
    this.hidden = detail && !this.spawnId && !this.rows.length && !this.error;
    return html`<section aria-label="Worker results">
      ${
        detail
          ? nothing
          : html` <view-header
                headerText="Worker results"
                description="Recent supervised workers, newest first."
              >
                <sl-button
                  slot="main-column"
                  size="small"
                  href=${consoleHref('/console/runtime-sessions')}
                  >Sessions</sl-button
                >
              </view-header>
              <nav aria-label="Filter results">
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
                      >${label}</sl-button
                    >`
                )}
              </nav>`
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
