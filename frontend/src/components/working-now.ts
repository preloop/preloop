import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { SectionRefused } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import {
  querySessions,
  SessionReadError,
  type SessionPage,
  type SessionRow,
} from '../session-reader-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { agentKindLabel } from '../utils/agent-kinds';
import { sessionCaseHref } from '../utils/session-window';

const SHOWN = 3;
/** Coming back to the page after this long reads the line again. */
const STALE_MS = 60_000;

const LIVE = { resource: 'console.home.live' } as const;

/** A refusal hides this line and leaves the rest of Home in place. */
async function readLive(signal: AbortSignal): Promise<SessionPage> {
  try {
    return await querySessions(
      { limit: SHOWN, filters: { version: 2, state: 'live', sort: 'live' } },
      signal
    );
  } catch (error) {
    if (error instanceof SessionReadError && [401, 403].includes(error.status))
      throw new SectionRefused();
    throw error;
  }
}

function who(row: SessionRow): string {
  return (
    row.agent_name ||
    (row.agent_kind ? agentKindLabel(row.agent_kind) : 'Agent')
  );
}

/** "Agent: task", without the name twice when the title starts with it. */
function label(row: SessionRow): string {
  const name = who(row);
  const title = row.display_title;
  return title.startsWith(`${name}:`) ? title : `${name}: ${title}`;
}

/**
 * What agents are doing now, on one line of Home. It reads the first rows of
 * the Live list, and keeps the same height while loading, empty or full, so
 * nothing below it moves.
 */
@customElement('working-now')
export class WorkingNow extends LitElement {
  @state() private page?: SessionPage;
  @state() private failed = false;
  @state() private refused = false;
  private readAt = 0;
  private request?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      :host([hidden]) {
        display: none;
      }
      p {
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-small);
        height: 1.5em;
        margin: var(--sl-spacing-x-small) 0 0;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      strong {
        flex: none;
        font-weight: 600;
        color: var(--sl-color-neutral-800);
      }
      .rows {
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      p > a,
      button {
        flex: none;
        margin-inline-start: auto;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener('visibilitychange', this.returned);
    void this.read();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    document.removeEventListener('visibilitychange', this.returned);
    this.request?.abort();
  }

  private returned = (): void => {
    if (!document.hidden && Date.now() - this.readAt > STALE_MS)
      void this.read();
  };

  private get allowed(): boolean {
    const session = currentConsoleSession();
    return (
      !!session?.enabled &&
      !session.cache.disposed &&
      hasPermission(session.permissions, 'view_runtime_sessions')
    );
  }

  private read = async (): Promise<void> => {
    if (!this.allowed) return;
    this.request?.abort();
    const request = (this.request = new AbortController());
    this.readAt = Date.now();
    const { cache } = currentConsoleSession()!;
    try {
      // The last answer keeps the line filled while it is read again.
      const { hit, refresh } = cache.read(LIVE, readLive, request.signal);
      if (hit) this.page = hit.value;
      const page = await refresh;
      if (request.signal.aborted) return;
      this.page = page;
      this.failed = false;
    } catch (error) {
      if (request.signal.aborted) return;
      this.page = undefined;
      this.refused = error instanceof SectionRefused;
      this.failed = !this.refused;
    }
  };

  render(): unknown {
    if (!this.allowed || this.refused) return nothing;
    if (this.failed)
      return html`<p role="status">
        Could not check what agents are doing.
        <button class="link" @click=${this.read}>Retry</button>
      </p>`;
    const page = this.page;
    if (!page)
      return html`<p aria-busy="true"><strong>Working now</strong></p>`;
    if (!page.total)
      return html`<p>
        <strong>Working now</strong><span class="rows">No live sessions.</span>
      </p>`;
    const rest = page.total - Math.min(page.items.length, SHOWN);
    return html`<p>
      <strong>${page.total.toLocaleString()} working now</strong>
      <span class="rows"
        >${page.items
          .slice(0, SHOWN)
          .map(
            (row, i) =>
              html`${i ? ' · ' : ''}<a
                  href=${sessionCaseHref(row.id, { mode: 'live' })}
                  >${label(row)}</a
                >`
          )}${rest > 0 ? ` · ${rest.toLocaleString()} more` : ''}</span
      >
      <a href="/console/sessions?status=live">Open Live</a>
    </p>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'working-now': WorkingNow;
  }
}
