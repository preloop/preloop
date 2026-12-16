import '../../components/builtin-agent-settings';
import { consoleSessionReady } from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
import '../../components/view-header';
/**
 * Sessions: the conversations you can continue, across every agent.
 *
 * The console's sessions-first home, the same list the phones open on
 * (`GET /api/v1/agent-sessions`). A row continues its conversation in place:
 * it is a link to the Talk route in this tab, so Back returns here. The
 * server leaves out sessions nobody talked in and titles untitled ones from
 * their first prompt; a status chip says what the session is doing, never
 * "Running" for one that is idle.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';

import {
  type AgentSessionItem,
  agentSessionStatusLabel,
  agentSessionStatusVariant,
  listAgentSessions,
} from '../../agent-sessions-api';
import consoleStyles from '../../styles/console-styles.css?inline';
import { parseUTCDate } from '../../utils/date';
import { pageTitle } from '../../utils/page-title';
import { offlineReasonText } from '../../utils/talk-control';
import { talkRoutePath } from '../../utils/talk-window';

@customElement('agent-sessions-view')
export class AgentSessionsView extends LitElement {
  @state() private items: AgentSessionItem[] = [];
  @state() private nextCursor: string | null = null;
  @state() private loading = true;
  @state() private loadingMore = false;
  @state() private error: string | null = null;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      @media (max-width: 767px), (pointer: coarse) {
        view-header a {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
      h1 {
        font-size: var(--console-text-h1);
        font-weight: 600;
        margin: 0;
      }
      .list {
        list-style: none;
        margin: 0;
        padding: 0;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--console-card-radius);
        box-shadow: var(--console-card-shadow);
      }
      .list li + li {
        border-top: 1px solid var(--console-hairline);
      }
      .row {
        display: grid;
        grid-template-columns: minmax(0, 1fr) auto;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        color: inherit;
        text-decoration: none;
      }
      a.row:hover {
        background: var(--console-hover-tint);
        text-decoration: none;
      }
      .title {
        font-size: var(--console-text-body);
        font-weight: 600;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .meta {
        grid-column: 1 / -1;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .chips {
        display: flex;
        gap: var(--sl-spacing-x-small);
        align-items: center;
        justify-self: end;
      }
      .agent {
        color: var(--sl-color-neutral-900);
        font-weight: 600;
      }
      .exchange::before {
        content: ' · ';
      }
      @media (max-width: 540px) {
        .exchange {
          display: block;
        }
        .exchange::before {
          content: none;
        }
        .row {
          grid-template-columns: minmax(0, 1fr);
        }
        .chips {
          grid-row: 3;
          justify-self: start;
          flex-wrap: wrap;
        }
      }
      .more {
        margin-top: var(--sl-spacing-medium);
        text-align: center;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (window.location.pathname === '/console/agent') {
      void consoleSessionReady().then(() => {
        if (this.isConnected) this.requestUpdate();
      });
    } else void this.load();
  }

  protected override updated(): void {
    // The classic heading doesn't use view-header, including after a switch.
    if (this.isConnected && !isNewConsole())
      document.title = pageTitle('Resume conversations');
  }

  protected override updated(): void {
    // The classic heading doesn't use view-header, including after a switch.
    if (this.isConnected && !isNewConsole())
      document.title = pageTitle('Resume conversations');
  }

  private async load(cursor: string | null = null): Promise<void> {
    if (cursor) this.loadingMore = true;
    else this.loading = true;
    this.error = null;
    try {
      const page = await listAgentSessions({ status: 'all', cursor });
      this.items = cursor ? [...this.items, ...page.items] : page.items;
      this.nextCursor = page.next_cursor;
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not load sessions';
    } finally {
      this.loading = false;
      this.loadingMore = false;
    }
  }

  private renderRow(item: AgentSessionItem) {
    const when = item.last_exchange_at ?? item.last_activity_at;
    const date = when ? parseUTCDate(when) : null;
    const offline = item.control_online
      ? null
      : offlineReasonText(item.control_offline_reason);
    const body = html`
      <span class="title">${item.title || 'Untitled session'}</span>
      <span class="chips">
        ${
          item.queued_prompts > 0
            ? html`<sl-badge variant="neutral" pill data-testid="queued-chip"
                >${item.queued_prompts} queued</sl-badge
              >`
            : nothing
        }
        ${
          agentSessionStatusVariant(item.status) === 'warning'
            ? html`<sl-badge variant="warning" pill data-testid="status-chip"
                >${agentSessionStatusLabel(item.status)}</sl-badge
              >`
            : html`<sl-badge variant="neutral" pill data-testid="status-chip"
                >${agentSessionStatusLabel(item.status)}</sl-badge
              >`
        }
      </span>
      <span class="meta">
        <span class="agent">${item.agent_name || item.agent_kind}</span>${
          date && Number.isFinite(date.getTime())
            ? html`<span class="exchange">
                ${item.last_exchange_at ? 'Last exchange' : 'Last activity'}
                <time datetime=${date.toISOString()}>
                  ${date.toLocaleString(undefined, {
                    dateStyle: 'medium',
                    timeStyle: 'short',
                  })}
                </time>
              </span>`
            : nothing
        }${offline ? html` · ${offline}` : nothing}
      </span>
    `;
    return html`<li data-session-id=${item.runtime_session_id}>
      ${
        item.managed_agent_id
          ? html`<a
              class="row"
              href=${talkRoutePath(
                item.managed_agent_id,
                item.runtime_session_id,
                {
                  sourceContext: 'sessions-home',
                }
              )}
              >${body}</a
            >`
          : html`<div class="row">${body}</div>`
      }
    </li>`;
  }

  private get builtin(): boolean {
    return isNewConsole() && window.location.pathname === '/console/agent';
  }

  render() {
    if (!this.builtin && window.location.pathname === '/console/agent')
      return html`<a href="/console/sessions">Sessions</a>`;
    if (this.builtin)
      return html`<builtin-agent-settings
        page="conversations"
      ></builtin-agent-settings>`;
    return html`
      <div class="console-page">
        ${
          isNewConsole()
            ? html`<view-header headerText="Can continue"
                ><a slot="main-column" href="/console/sessions"
                  >All sessions</a
                ></view-header
              >`
            : html`<div class="header">
                <h1>Resume conversations</h1>
                <a href=${consoleHref('/console/runtime-sessions')}
                  >All sessions</a
                >
              </div>`
        }
        ${
          this.loading
            ? html`<div class="loading-container">
                <sl-spinner></sl-spinner>
              </div>`
            : this.error
              ? html`<p class="meta" role="alert">${this.error}</p>`
              : this.items.length === 0
                ? html`<div class="empty-state">
                    <p>No conversations yet.</p>
                    <p class="meta">
                      Open an agent and press Talk to start one. Conversations
                      from the phone apps show up here too.
                    </p>
                  </div>`
                : html`<ul class="list">
                      ${repeat(
                        this.items,
                        (item) => item.runtime_session_id,
                        (item) => this.renderRow(item)
                      )}
                    </ul>
                    ${
                      this.nextCursor
                        ? html`<div class="more">
                            <sl-button
                              size="small"
                              ?loading=${this.loadingMore}
                              @click=${() => void this.load(this.nextCursor)}
                              >Load more</sl-button
                            >
                          </div>`
                        : nothing
                    }`
        }
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'agent-sessions-view': AgentSessionsView;
  }
}
