import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import { currentConsoleSession } from '../console-session';
import {
  querySessions,
  type SessionPage,
  type SessionRow,
  type SubagentCounts,
} from '../session-reader-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { formatAbsoluteTime, formatRelativeTime } from '../utils/date';
import { sessionLabels } from '../utils/session-labels';
import { sessionTitle } from '../utils/session-title';
import { sessionCaseHref, sessionEntryMode } from '../utils/session-window';
import { statusBadge } from '../utils/status-badge';

/** "15 subagents · 7 running, 6 finished, 2 idle". Counts cover every depth. */
export function subagentSummary(counts: SubagentCounts): string {
  const { total, running, finished } = counts;
  // A list row that is neither says Idle.
  const idle = Math.max(0, total - running - finished);
  return (
    total.toLocaleString() +
    (total === 1 ? ' subagent' : ' subagents') +
    ` · ${running.toLocaleString()} running, ${finished.toLocaleString()} finished` +
    (idle ? `, ${idle.toLocaleString()} idle` : '')
  );
}

/** Text and link from a subagent to the session that started it. */
export function subagentOrigin(row: SessionRow): unknown {
  if (!row.is_subagent) return nothing;
  return row.parent
    ? html`Subagent of
        <a
          class="link"
          data-testid="session-parent"
          href=${sessionCaseHref(row.parent.id, { mode: 'live' })}
          >${row.parent.title}</a
        >`
    : 'Subagent';
}

/** Turn state says when a subagent answered; it has no person to wait for. */
function subagentState(row: SessionRow): unknown {
  if (row.state === 'ended' || row.control.turn_state === 'your_turn')
    return statusBadge('Finished', 'neutral');
  return row.state === 'live'
    ? statusBadge('Running', 'success')
    : statusBadge('Idle', 'neutral');
}

/**
 * The sessions one session started, folded behind their counts. A subagent
 * that started others carries the same fold, so any depth can be opened. The
 * list is read when it is opened, never with the page around it.
 */
@customElement('session-subagents')
export class SessionSubagents extends LitElement {
  @property() parentId = '';
  @property({ attribute: false }) counts?: SubagentCounts | null;
  @property({ type: Boolean }) open = false;
  @state() private page?: SessionPage;
  @state() private loading = false;
  @state() private failed = false;
  private request?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      button {
        font: inherit;
        color: var(--console-link-color);
        background: none;
        border: 0;
        padding: 0;
        min-height: var(--hit, 32px);
        cursor: pointer;
        text-align: start;
      }
      ul {
        list-style: none;
        margin: 0 0 var(--sl-spacing-x-small);
        padding: 0 0 0 var(--sl-spacing-small);
        border-inline-start: 1px solid var(--console-hairline);
      }
      li {
        padding: var(--sl-spacing-2x-small) 0;
      }
      .row {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }
      .row a {
        flex: 0 1 auto;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        color: var(--console-link-color);
        font-size: var(--console-text-body);
      }
      .row > * {
        flex: none;
      }
      .when {
        white-space: nowrap;
      }
      p {
        margin: 0;
      }
      .row small {
        display: block;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow: hidden;
        text-overflow: ellipsis;
      }
      @media (max-width: 767px), (pointer: coarse) {
        button,
        .row {
          min-height: 44px;
        }
      }
    `,
  ];

  protected willUpdate(changed: Map<string, unknown>): void {
    if (changed.has('parentId')) this.page = undefined;
    const before = changed.get('counts') as SubagentCounts | undefined;
    const moved =
      changed.has('counts') &&
      JSON.stringify(before) !== JSON.stringify(this.counts);
    if (this.open && (changed.has('open') || changed.has('parentId') || moved))
      void this.read();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.request?.abort();
  }

  private async read(more = false): Promise<void> {
    const cache = currentConsoleSession()?.cache;
    if (!this.parentId || !cache || cache.disposed) return;
    this.request?.abort();
    const request = (this.request = new AbortController());
    const parent = this.parentId;
    const load = (signal: AbortSignal) =>
      querySessions(
        {
          parent_id: parent,
          filters: { version: 2, sort: 'started' },
          cursor: more ? this.page?.next_cursor : null,
        },
        signal
      );
    this.loading = true;
    this.failed = false;
    try {
      let page: SessionPage;
      if (more) {
        page = await load(request.signal);
        page = { ...page, items: [...(this.page?.items ?? []), ...page.items] };
      } else {
        const { hit, refresh } = cache.read<SessionPage>(
          { resource: 'sessions', filters: { parent } },
          load,
          request.signal
        );
        if (hit && !this.page) this.page = hit.value;
        page = await refresh;
      }
      if (!request.signal.aborted) this.page = page;
    } catch {
      if (!request.signal.aborted) this.failed = true;
    } finally {
      if (!request.signal.aborted) this.loading = false;
    }
  }

  private toggle(): void {
    this.open = !this.open;
    this.dispatchEvent(
      new CustomEvent('subagents-toggle', { detail: this.open })
    );
  }

  private renderList(): unknown {
    const page = this.page;
    if (!page)
      return html`<p role="status">
        ${
          this.failed
            ? html`Could not load the subagents.
                <button @click=${() => this.read()}>Retry</button>`
            : 'Loading subagents…'
        }
      </p>`;
    const below = (this.counts?.total ?? 0) - page.total;
    return html`${
        below > 0
          ? html`<p data-testid="subagent-depth">
              ${page.total.toLocaleString()} started by this session,
              ${below.toLocaleString()} by its subagents.
            </p>`
          : nothing
      }
      <ul>
        ${repeat(
          page.items,
          (row) => row.id,
          (row) =>
            html`<li>
              <div class="row">
                <a
                  href=${sessionCaseHref(row.id, { mode: sessionEntryMode(row) })}
                  title=${sessionTitle(row)}
                  >${sessionTitle(row)}${sessionLabels(row) ? html`<small>${sessionLabels(row)}</small>` : nothing}</a
                >
                ${subagentState(row)}
                <time
                  class="when"
                  datetime=${row.last_activity_at}
                  title=${formatAbsoluteTime(row.last_activity_at)}
                  >${formatRelativeTime(row.last_activity_at)}</time
                >
              </div>
              ${
                row.subagents
                  ? html`<session-subagents
                      .parentId=${row.runtime_session_id ?? ''}
                      .counts=${row.subagents}
                    ></session-subagents>`
                  : nothing
              }
            </li>`
        )}
      </ul>
      ${
        this.failed
          ? html`<p role="status">
              Could not read the subagents again.
              <button @click=${() => this.read()}>Retry</button>
            </p>`
          : page.next_cursor
            ? html`<button
                ?disabled=${this.loading}
                @click=${() => this.read(true)}
              >
                Show more (${page.items.length.toLocaleString()} of
                ${page.total.toLocaleString()})
              </button>`
            : nothing
      }`;
  }

  render(): unknown {
    if (!this.counts?.total) return nothing;
    return html`<button
        type="button"
        aria-expanded=${this.open}
        @click=${this.toggle}
      >
        ${this.open ? 'Hide' : 'Show'} ${subagentSummary(this.counts)}
      </button>
      ${this.open ? this.renderList() : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'session-subagents': SessionSubagents;
  }
}
