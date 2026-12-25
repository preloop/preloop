import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { disclose } from '../console-motion';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import consoleStyles from '../styles/console-styles.css?inline';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { knownState, signInError } from '../utils/mcp-sign-in';
import { invalidateTools } from './tool-directory';
import {
  outcomeChip,
  outcomeFilter,
  outcomeWords,
  type OutcomeKey,
} from './tool-outcomes';
import type { MCPServer } from './mcp-server-card';
import './upstream-connections';

interface MyServer {
  id: string;
  name: string;
  status: string;
  shared: boolean;
  auth_type: string;
  connection_mode: string;
  sign_in: { state: string; sign_in_error: string | null } | null;
  callable: number;
  outcomes: Partial<Record<OutcomeKey, number>>;
  /** Built once per read, so a render never closes an open sign-in. */
  summary?: MCPServer;
}

interface MyTool {
  id: string;
  name: string;
  description: string;
  outcome: OutcomeKey;
  outcome_reason: string;
  after_sign_in: boolean;
}

interface ToolPage {
  items: MyTool[];
  matched: number;
  outcomes: Partial<Record<OutcomeKey, number>>;
  nextCursor: string | null;
}

const signInPage = (id: string): string =>
  '/console/tools?connect=' + encodeURIComponent(id);

function withSummary(server: MyServer): MyServer {
  const state = server.sign_in?.state;
  if (server.shared || !knownState(state)) return server;
  return {
    ...server,
    summary: {
      id: server.id,
      name: server.name,
      status: server.status,
      auth_type: server.auth_type,
      connection_mode: 'per_member',
      is_shared: false,
      member_connection_state: state,
      member_sign_in_error: signInError(state, server.sign_in?.sign_in_error),
    } as MCPServer,
  };
}

/** `12 tools you can call, 3 of them need approval` */
export function callableSummary(
  server: Pick<MyServer, 'callable' | 'outcomes'>
): string {
  const n = server.callable;
  if (!n) return 'No tools you can call';
  const held = server.outcomes.approval ?? 0;
  const open = server.outcomes.depends ?? 0;
  return [
    `${n.toLocaleString()} ${n === 1 ? 'tool' : 'tools'} you can call`,
    held &&
      `${held.toLocaleString()} ${held === 1 ? 'needs' : 'need'} approval`,
    open &&
      `${open.toLocaleString()} ${open === 1 ? 'depends' : 'depend'} on the call`,
  ]
    .filter(Boolean)
    .join(', ');
}

/** The signed-in member's own servers. Needs no directory permission. */
@customElement('my-servers')
export class MyServers extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        --target: 32px;
        display: block;
        overflow-wrap: anywhere;
        margin-block-end: 1rem;
      }
      h2 {
        font-size: 1.05rem;
        margin: 0 0 0.25rem;
      }
      p {
        margin: 0;
      }
      .cards {
        display: grid;
        gap: 0.75rem;
        margin-block-start: 0.75rem;
      }
      article {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-large);
        padding: 0.75rem 1.25rem;
      }
      .head {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 0.5rem 1rem;
      }
      .head > :first-child {
        flex: 1 1 14rem;
        min-width: 0;
      }
      h3 {
        font-size: var(--console-text-card-title, 1rem);
        margin: 0;
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
        line-height: 1.55;
      }
      .unseen {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
      }
      .sign-in {
        display: inline-flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem;
      }
      .bar {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 0.5rem;
        margin-block: 0.75rem 0.25rem;
      }
      .bar input {
        flex: 1 1 12rem;
        max-width: 20rem;
      }
      input,
      select {
        box-sizing: border-box;
        min-width: 0;
        min-height: var(--target);
        font: inherit;
        color: inherit;
        background: transparent;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 0 0.5rem;
      }
      ul {
        list-style: none;
        margin: 0;
        padding: 0;
        max-height: 60dvh;
        overflow: auto;
      }
      li {
        display: grid;
        grid-template-columns: minmax(0, 1.2fr) 7.5rem minmax(0, 1.6fr);
        align-items: center;
        gap: 0.25rem 0.75rem;
        padding-block: 0.5rem;
        border-top: 1px solid var(--console-hairline);
      }
      li b {
        font-weight: 500;
      }
      li .meta {
        display: block;
      }
      .about {
        display: -webkit-box;
        -webkit-box-orient: vertical;
        -webkit-line-clamp: 1;
        overflow: hidden;
      }
      sl-button {
        --sl-input-height-small: var(--target);
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --target: 44px;
        }
      }
      @media (max-width: 767px) {
        article {
          padding: 0.75rem;
        }
        li {
          grid-template-columns: minmax(0, 1fr) auto;
        }
        li > :last-child {
          grid-column: 1 / -1;
        }
        .bar input {
          max-width: none;
          flex-basis: 100%;
        }
      }
    `,
  ];

  @state() private servers?: MyServer[];
  @state() private failed = false;
  @state() private open = '';
  @state() private tools: MyTool[] = [];
  @state() private page?: ToolPage;
  @state() private toolsFailed = false;
  @state() private loading = false;
  @state() private query = '';
  @state() private outcome = '';
  private read?: AbortController;
  private toolRead?: AbortController;
  private timer?: number;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    this.read?.abort();
    this.toolRead?.abort();
    window.clearTimeout(this.timer);
    super.disconnectedCallback();
  }

  private async fetch<T>(path: string, signal: AbortSignal): Promise<T> {
    const identity = getConsoleReaderIdentity();
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/auth/users/me/servers' + path,
      {
        signal,
        cache: 'no-store',
        isCurrent: () => identity === getConsoleReaderIdentity(),
      }
    );
    if (!response.ok) throw new Error();
    return response.json() as Promise<T>;
  }

  private load = async (): Promise<void> => {
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    this.failed = false;
    try {
      const { items } = await this.fetch<{ items: MyServer[] }>('', signal);
      if (!Array.isArray(items)) throw new Error();
      if (signal.aborted) return;
      // What the member can use comes first. The server sorts by name.
      this.servers = items
        .map(withSummary)
        .sort((a, b) => Number(!a.callable) - Number(!b.callable));
    } catch {
      if (!signal.aborted) this.failed = true;
    }
  };

  private async loadTools(more = false): Promise<void> {
    this.toolRead?.abort();
    const { signal } = (this.toolRead = new AbortController());
    const params = new URLSearchParams({
      query: this.query,
      outcome: this.outcome,
      cursor: (more && this.page?.nextCursor) || '0',
    });
    this.toolsFailed = false;
    this.loading = true;
    try {
      const page = await this.fetch<ToolPage>(
        `/${encodeURIComponent(this.open)}/tools?${params}`,
        signal
      );
      if (signal.aborted) return;
      this.tools = more ? [...this.tools, ...page.items] : page.items;
      this.page = page;
    } catch {
      if (!signal.aborted) this.toolsFailed = true;
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private toggle(id: string): void {
    this.toolRead?.abort();
    this.open = this.open === id ? '' : id;
    this.tools = [];
    this.page = undefined;
    this.query = this.outcome = '';
    if (this.open) void this.loadTools();
  }

  private signedIn = (): void => {
    const cache = currentConsoleSession()?.cache;
    if (cache) invalidateTools(cache);
    void this.load();
    if (this.open) void this.loadTools();
  };

  /** State and button for a personal sign-in, or whose sign-in calls use. */
  private signIn(server: MyServer): unknown {
    const { sign_in } = server;
    if (server.status === 'disabled') return 'Turned off';
    if (server.connection_mode !== 'per_member')
      return server.auth_type === 'none'
        ? 'No sign-in needed'
        : 'Uses the account’s sign-in';
    if (!server.summary)
      return html`<a href=${signInPage(server.id)}>Check your sign-in</a>`;
    return html`<upstream-connections
        .summary=${server.summary}
        @member-connections-changed=${this.signedIn}
      ></upstream-connections>
      ${sign_in?.state === 'connected' ? html`<a href=${signInPage(server.id)} aria-label=${'Manage your sign-in to ' + server.name}>Manage</a>` : nothing}`;
  }

  private card(server: MyServer): unknown {
    const open = this.open === server.id;
    const waiting =
      server.connection_mode === 'per_member' &&
      !server.shared &&
      server.sign_in?.state !== 'connected';
    const total = Object.values(server.outcomes).reduce((a, b) => a + b, 0);
    return html`<article>
      <div class="head">
        <div>
          <h3>${server.name}</h3>
          <p>
            ${waiting && server.callable ? 'Once you sign in: ' : ''}${callableSummary(server)}
          </p>
        </div>
        <div class="meta sign-in">${this.signIn(server)}</div>
        ${
          total
            ? html`<sl-button
                size="small"
                @click=${() => this.toggle(server.id)}
                >${open ? 'Hide tools' : 'See tools'}<span class="unseen">
                  on ${server.name}</span
                ></sl-button
              >`
            : nothing
        }
      </div>
      ${disclose(open, () => html`<div>${this.toolList(server)}</div>`)}
    </article>`;
  }

  private toolList(server: MyServer): unknown {
    const counts = this.page?.outcomes ?? server.outcomes;
    return html`<div class="bar">
        <input
          type="search"
          maxlength="255"
          aria-label=${'Search tools on ' + server.name}
          placeholder="Search tools"
          .value=${this.query}
          @input=${(event: Event) => {
            this.query = (event.target as HTMLInputElement).value;
            window.clearTimeout(this.timer);
            this.timer = window.setTimeout(() => void this.loadTools(), 180);
          }}
        />
        <select
          aria-label="Outcome"
          @change=${(event: Event) => {
            this.outcome = (event.target as HTMLSelectElement).value;
            void this.loadTools();
          }}
        >
          <option value="" ?selected=${!this.outcome}>All outcomes</option>
          ${outcomeFilter
            .filter(([key]) => counts[key as OutcomeKey])
            .map(
              ([key, word]) =>
                html`<option value=${key} ?selected=${this.outcome === key}>
                  ${word} · ${counts[key as OutcomeKey]}
                </option>`
            )}
        </select>
        <span class="meta" role="status"
          >${this.page ? this.page.matched.toLocaleString() + (this.page.matched === 1 ? ' tool' : ' tools') : 'Loading tools…'}</span
        >
      </div>
      ${this.toolsFailed ? html`<p role="alert">Could not load these tools. <sl-button size="small" @click=${() => this.loadTools()}>Retry</sl-button></p>` : nothing}
      <ul aria-label=${'Tools on ' + server.name} aria-busy=${this.loading}>
        ${this.tools.map(
          (tool) =>
            html`<li>
              <span
                ><b>${tool.name}</b
                ><span class="meta about" title=${tool.description}
                  >${tool.description}</span
                ></span
              >
              <span aria-label=${outcomeWords[tool.outcome]}
                >${outcomeChip(tool.outcome)}</span
              >
              <span class="meta"
                >${tool.outcome_reason}${tool.after_sign_in ? ' You need to sign in first.' : ''}</span
              >
            </li>`
        )}
      </ul>
      ${this.page && !this.page.matched ? html`<p class="meta">No matching tools.</p>` : nothing}
      ${
        this.page?.nextCursor
          ? html`<sl-button
              size="small"
              ?loading=${this.loading}
              @click=${() => this.loadTools(true)}
              >Load more</sl-button
            >`
          : nothing
      }`;
  }

  private get mayAsk(): boolean {
    const permissions = currentConsoleSession()?.permissions;
    return (
      hasPermission(permissions, 'view_mcp_servers') &&
      !hasPermission(permissions, 'create_mcp_servers')
    );
  }

  render(): unknown {
    return html`<section aria-labelledby="your-servers">
      <h2 id="your-servers">Your servers</h2>
      <p class="meta">
        What happens when you call a tool. An agent of yours can have less.
      </p>
      ${this.failed ? html`<p role="alert">Could not load your servers. <sl-button size="small" @click=${this.load}>Retry</sl-button></p>` : nothing}
      ${
        this.servers
          ? this.servers.length
            ? html`<div class="cards">
                ${this.servers.map((server) => this.card(server))}
              </div>`
            : html`<p>
                No servers yet. An account admin can give you access to one.
                ${this.mayAsk ? html`<a href="/console/tools?dialog=ask">Ask for a server</a>` : nothing}
              </p>`
          : this.failed
            ? nothing
            : html`<p role="status">Loading your servers…</p>`
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'my-servers': MyServers;
  }
}
