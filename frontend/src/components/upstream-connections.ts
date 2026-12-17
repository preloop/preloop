import {
  LitElement,
  css,
  html,
  nothing,
  type PropertyValues,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import type { MCPServer } from './mcp-server-card';
import { memberConnection, type ConnectionState } from '../utils/mcp-sign-in';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id: string;
  mode: string;
  user_id?: string;
  agent_id?: string;
  api_key_id?: string;
  principal_name?: string;
  consented_at?: string;
}
interface Connection {
  server_id: string;
  name: string;
  auth_type: string;
  state: ConnectionState;
  can_administer: boolean;
  provider_identity?: string;
  assignments: Assignment[];
}
type SignInTarget = Pick<
  Connection,
  'server_id' | 'name' | 'auth_type' | 'state'
>;

interface Member {
  user_id: string;
  username: string;
  state: ConnectionState;
  last_used_at?: string;
}

const root = REST_API_PREFIX + '/upstream-connections';
async function request(path: string, method = 'GET', body?: object) {
  const response = await fetchWithAuth(root + path, {
    method,
    cache: 'no-store',
    ...(body
      ? {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok)
    throw new Error('Connection settings could not be saved or loaded.');
  return response.status === 204 ? undefined : response.json();
}

@customElement('upstream-connections')
export class UpstreamConnections extends LitElement {
  /** Inventory summaries need no per-card requests. */
  @property({ attribute: false }) summary?: MCPServer;
  @property({ attribute: false }) inventory?: MCPServer[];
  @property() serverId = '';
  @property() principalId = '';
  @property() kind: 'agent' | 'key' = 'agent';
  @state() private rows: Connection[] = [];
  @state() private members: Record<string, Member[]> = {};
  @state() private assigned: Record<string, Assignment> = {};
  @state() private editing = '';
  @state() private choice = '';
  @state() private error = '';
  @state() private busy = false;
  private generation = 0;

  static styles = css`
    :host {
      display: block;
    }
    .summary {
      display: inline-flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
      align-items: center;
    }
    section {
      border: 1px solid var(--console-hairline);
      border-radius: 8px;
      padding: 1rem;
      margin: 1rem 0;
    }
    h2 {
      margin: 0 0 0.75rem;
      font-size: 1.1rem;
    }
    .row {
      display: flex;
      align-items: center;
      gap: 0.75rem;
      flex-wrap: wrap;
      padding: 0.55rem 0;
    }
    .title {
      flex: 1;
      min-width: 9rem;
    }
    small {
      display: block;
      color: var(--console-meta-color);
    }
    label {
      display: grid;
      gap: 0.25rem;
    }
    input,
    select {
      font: inherit;
      color: inherit;
      background: var(--sl-input-background-color);
      border: 1px solid var(--console-hairline);
      border-radius: 4px;
      padding: 0.4rem;
    }
    table {
      width: 100%;
      text-align: left;
      font-size: 0.9rem;
    }
    th,
    td {
      padding: 0.4rem;
    }
    [role='alert'] {
      color: var(--sl-color-danger-600);
    }
  `;

  protected willUpdate(changed: PropertyValues<this>): void {
    // A detail render can wrap the same server in a new array. A fresh
    // server record, even with unchanged status, must recheck the identity.
    const previous = changed.get('inventory');
    const refreshed =
      changed.has('inventory') &&
      (previous?.length !== this.inventory?.length ||
        this.inventory?.some((server, i) => server !== previous?.[i]));
    if (
      !changed.has('summary') &&
      !changed.has('serverId') &&
      !changed.has('principalId') &&
      !changed.has('kind') &&
      !refreshed
    )
      return;

    ++this.generation;
    this.clearRows();
    this.error = '';
    this.busy = false;
    if (!this.summary) void this.load();
  }

  private clearRows(): void {
    this.rows = [];
    this.members = {};
    this.assigned = {};
    this.editing = '';
    this.choice = '';
  }

  private current(generation: number): boolean {
    return this.isConnected && generation === this.generation;
  }

  private path(row: SignInTarget): string {
    return (
      '/' + row.server_id + '/assignments/' + this.kind + '/' + this.principalId
    );
  }

  private async load(): Promise<void> {
    const generation = this.generation;
    try {
      const all: Connection[] = await request('');
      if (!this.current(generation)) return;
      const rows = all.filter(
        (r) =>
          (!this.serverId || r.server_id === this.serverId) &&
          (!this.principalId || r.can_administer)
      );
      const members: Record<string, Member[]> = {};
      const assigned: Record<string, Assignment> = {};
      await Promise.all(
        rows.map(async (row) => {
          if ((this.serverId || this.principalId) && row.can_administer)
            members[row.server_id] = await request(
              '/' + row.server_id + '/members'
            );
          if (this.principalId && this.current(generation))
            assigned[row.server_id] = await request(this.path(row));
        })
      );
      if (!this.current(generation)) return;
      this.error = '';
      this.rows = rows;
      this.members = members;
      this.assigned = assigned;
      const params = new URLSearchParams(location.search);
      const target = params.get('connect');
      if (this.principalId && this.kind === 'key') {
        const id = params.get('assign');
        if (id && rows.some((row) => row.server_id === id)) {
          await this.updateComplete;
          if (!this.current(generation)) return;
          this.renderRoot
            .querySelector(`[data-server="${CSS.escape(id)}"]`)
            ?.scrollIntoView({ block: 'center' });
        }
      }
      if (
        !this.principalId &&
        target &&
        rows.some((r) => r.server_id === target)
      ) {
        await this.updateComplete;
        if (!this.current(generation)) return;
        this.scrollIntoView({ block: 'center' });
      }
    } catch (e) {
      if (!this.current(generation)) return;
      this.clearRows();
      this.error = (e as Error).message;
    }
  }

  private async act(work: () => Promise<unknown>): Promise<void> {
    if (this.busy || !this.isConnected) return;
    const generation = this.generation;
    const previous = this.summary
      ? [this.summary.id]
      : this.rows.map((row) => row.server_id);
    this.busy = true;
    this.error = '';
    try {
      await work();
      if (!this.current(generation)) return;
      this.editing = '';
      await this.load();
      if (this.current(generation) && !this.principalId) {
        // A removed row or refused refresh cannot leave a previous grant
        // on the card. Only invalidate servers this panel represented.
        const states = new Map(
          this.rows.map((row) => [row.server_id, row.state])
        );
        this.dispatchEvent(
          new CustomEvent('member-connections-changed', {
            bubbles: true,
            composed: true,
            detail: previous.map((server_id) => ({
              server_id,
              state: states.get(server_id) ?? null,
            })),
          })
        );
      }
    } catch (e) {
      if (this.current(generation)) this.error = (e as Error).message;
    } finally {
      if (this.current(generation)) this.busy = false;
    }
  }

  private async oauth(row: SignInTarget, scope: string): Promise<void> {
    const generation = this.generation;
    const { authorize_token } = await request(
      scope + '/authorize-token',
      'POST'
    );
    if (!this.current(generation)) return;
    location.assign(
      REST_API_PREFIX +
        '/mcp-servers/' +
        row.server_id +
        '/oauth/authorize?code=' +
        encodeURIComponent(authorize_token)
    );
  }

  private save(row: SignInTarget, form: HTMLFormElement): Promise<void> {
    if (
      !form.isConnected ||
      this.editing !== row.server_id ||
      !form.checkValidity()
    )
      return Promise.resolve();
    const data = new FormData(form);
    const token = data.get('token');
    if (this.principalId) {
      const generation = this.generation;
      const path = this.path(row);
      const mode = this.choice;
      return this.act(async () => {
        await request(path, 'PUT', {
          mode,
          user_id: data.get('user_id'),
          token,
        });
        if (
          this.current(generation) &&
          mode === 'service' &&
          row.auth_type === 'oauth'
        )
          await this.oauth(row, path);
      });
    }
    return this.act(() =>
      request('/' + row.server_id + '/token', 'PUT', { token })
    );
  }

  private editor(row: SignInTarget): TemplateResult {
    return html`<form
      class="row"
      @submit=${(e: SubmitEvent) => {
        e.preventDefault();
        void this.save(row, e.target as HTMLFormElement);
      }}
    >
      ${
        this.principalId
          ? html`<label
              >Use connection<select
                .value=${this.choice}
                @change=${(e: Event) => (this.choice = (e.target as HTMLSelectElement).value)}
              >
                <option value="unassigned">Unassigned</option>
                <option value="owner">Agent or key owner</option>
                <option value="member">Named member</option>
                <option value="service">Dedicated service connection</option>
              </select></label
            >`
          : nothing
      }
      ${
        this.principalId && this.choice === 'member'
          ? html`<label
              >Member<select name="user_id" required>
                <option value="" disabled selected>Choose a member</option>
                ${this.members[row.server_id]?.map((m) => html`<option value=${m.user_id} .selected=${m.user_id === this.assigned[row.server_id]?.user_id}>${m.username}</option>`)}
              </select></label
            >`
          : nothing
      }
      ${(!this.principalId || this.choice === 'service') && row.auth_type !== 'oauth' ? html`<label>Provider token<input type="password" name="token" autocomplete="off" required /></label>` : nothing}
      <sl-button
        size="small"
        type="submit"
        variant="primary"
        ?loading=${this.busy}
        >Save</sl-button
      >
      <sl-button size="small" @click=${() => (this.editing = '')}
        >Cancel</sl-button
      >
    </form>`;
  }

  private action(row: SignInTarget, assignment?: Assignment): TemplateResult {
    const label = this.principalId
      ? 'Assign connection'
      : memberConnection(row.state).action;
    return html`<sl-button
      size="small"
      ?disabled=${this.busy}
      @click=${() => {
        if (!this.principalId && row.auth_type === 'oauth')
          return this.act(() => this.oauth(row, '/' + row.server_id));
        this.editing = row.server_id;
        this.choice = assignment?.mode || 'unassigned';
      }}
      >${label}</sl-button
    >`;
  }

  private renderSummary(server: MCPServer): TemplateResult {
    if (server.member_connection_state == null || server.is_shared)
      return html`<span role="status">Unavailable</span>`;
    const row: SignInTarget = {
      server_id: server.id,
      name: server.name,
      auth_type: server.auth_type,
      state: server.member_connection_state,
    };
    const member = memberConnection(row.state);
    return html`<span
      class="summary"
      @click=${(event: Event) => event.stopPropagation()}
    >
      <span role="status">${member.label}</span>
      ${!member.connected && server.status !== 'disabled' ? this.action(row) : nothing}
      ${
        this.editing === server.id
          ? html`<sl-dialog
              open
              label=${'Sign in to ' + row.name}
              @sl-after-hide=${() => (this.editing = '')}
            >
              ${this.editor(row)}
              ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
            </sl-dialog>`
          : this.error
            ? html`<span role="alert">${this.error}</span>`
            : nothing
      }
    </span>`;
  }

  private row(row: Connection): TemplateResult {
    const assignment = this.assigned[row.server_id];
    const assignee = this.members[row.server_id]?.find(
      (m) => m.user_id === assignment?.user_id
    );
    const assignedState = assignee
      ? ' · ' + memberConnection(assignee.state).label
      : '';
    if (this.principalId && assignment?.mode === 'personal') {
      return html`<div class="row" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong
          ><small>Signed-in member’s own connection${assignedState}</small>
        </div>
      </div>`;
    }
    return html`<div class="row" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong>
          <small
            >${
              this.principalId
                ? assignment?.mode === 'member'
                  ? (assignee?.username || 'Named member') +
                    (assignment.consented_at
                      ? ' · consent recorded'
                      : ' · awaiting consent')
                  : (
                      {
                        owner: 'Owner connection',
                        service: 'Dedicated service connection',
                      } as Record<string, string>
                    )[assignment?.mode] || 'No connection assigned'
                : memberConnection(row.state).label +
                  (row.provider_identity ? ' as ' + row.provider_identity : '')
            }${assignedState}</small
          >
        </div>
        ${this.action(row, assignment)}
        ${!this.principalId && row.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id, 'DELETE'))}>Disconnect</sl-button>` : nothing}
      </div>
      ${this.editing === row.server_id ? this.editor(row) : nothing}
      ${
        !this.principalId
          ? row.assignments
              ?.filter((a) => a.mode === 'member' && !a.consented_at)
              .map(
                (a) =>
                  html`<p>
                    Allow ${a.principal_name || a.agent_id || a.api_key_id} to
                    use your connection?
                    <sl-button
                      size="small"
                      @click=${() => this.act(() => request('/' + row.server_id + '/consent/' + a.id, 'POST'))}
                      >Allow connection</sl-button
                    >
                  </p>`
              )
          : nothing
      }
      ${
        this.serverId && this.members[row.server_id]
          ? html`<h3>Member connections</h3>
              <table>
                <thead>
                  <tr>
                    <th>Member</th>
                    <th>Status</th>
                    <th>Last use</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  ${this.members[row.server_id].map(
                    (m) =>
                      html`<tr>
                        <td>${m.username}</td>
                        <td>${memberConnection(m.state).label}</td>
                        <td>
                          ${m.last_used_at ? new Date(m.last_used_at).toLocaleString() : '—'}
                        </td>
                        <td>
                          ${m.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id + '/members/' + m.user_id, 'DELETE'))}>Revoke</sl-button>` : nothing}
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>`
          : nothing
      }`;
  }

  render() {
    if (this.summary) return this.renderSummary(this.summary);
    if (!this.rows.length && !this.error) return nothing;
    return html`<section>
      <h2>${this.principalId ? 'Upstream connections' : 'Your connections'}</h2>
      ${this.rows.map((row) => this.row(row))}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    </section>`;
  }
}
