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
import {
  memberConnection,
  watchPendingSignIns,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id: string;
  mode: string;
  state?: ConnectionState;
  sign_in_error?: string | null;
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
  sign_in_error?: string | null;
  can_administer: boolean;
  provider_identity?: string;
  assignments: Assignment[];
}
type SignInTarget = Pick<
  Connection,
  'server_id' | 'name' | 'auth_type' | 'state' | 'sign_in_error'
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

  constructor() {
    super();
    watchPendingSignIns(
      this,
      () =>
        !this.summary &&
        !this.inventory &&
        this.rows.some((row) =>
          this.principalId
            ? this.assigned[row.server_id]?.state === 'connecting'
            : row.state === 'connecting'
        ),
      () => this.load(false)
    );
  }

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

  protected updated(changed: PropertyValues<this>): void {
    if (this.summary) {
      if (
        changed.has('summary') &&
        changed.get('summary')?.id !== this.summary.id
      ) {
        this.editing = '';
        this.error = '';
      }
      return;
    }
    if (
      changed.has('serverId') ||
      changed.has('principalId') ||
      changed.has('kind') ||
      (changed.has('inventory') && this.inventoryChanged())
    )
      void this.load();
  }

  /** Refresh open panels after a mode switch or a sign-in on another card. */
  private inventoryChanged(): boolean {
    const servers = this.inventory?.filter(
      (s) => s.connection_mode === 'per_member' && s.status !== 'disabled'
    );
    if (!servers) return false;
    const rows = new Map(this.rows.map((row) => [row.server_id, row]));
    return (
      servers.length !== rows.size ||
      servers.some((server) => {
        const row = rows.get(server.id);
        return (
          !row ||
          row.state !== server.member_connection_state ||
          (row.sign_in_error ?? null) !==
            (server.member_sign_in_error ?? null) ||
          row.name !== server.name ||
          row.auth_type !== server.auth_type
        );
      })
    );
  }

  private path(row: SignInTarget): string {
    return (
      '/' + row.server_id + '/assignments/' + this.kind + '/' + this.principalId
    );
  }

  private async load(scroll = true): Promise<void> {
    const generation = ++this.generation;
    try {
      const all: Connection[] = await request('');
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
          if (this.principalId)
            assigned[row.server_id] = await request(this.path(row));
        })
      );
      if (generation !== this.generation) return;
      this.error = '';
      this.rows = rows;
      this.members = members;
      this.assigned = assigned;
      if (!scroll) return;
      const params = new URLSearchParams(location.search);
      const target = params.get('connect');
      if (this.principalId) {
        const id = params.get('assign');
        if (id && rows.some((row) => row.server_id === id)) {
          await this.updateComplete;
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
        this.scrollIntoView({ block: 'center' });
      }
    } catch (e) {
      if (generation === this.generation) this.error = (e as Error).message;
    }
  }

  private async act(work: () => Promise<unknown>) {
    if (this.busy) return;
    this.busy = true;
    this.error = '';
    try {
      await work();
      this.editing = '';
      await this.load();
      if (!this.principalId && !this.error) {
        this.dispatchEvent(
          new CustomEvent('member-connections-changed', {
            bubbles: true,
            composed: true,
            detail: this.rows.map(({ server_id, state, sign_in_error }) => ({
              server_id,
              state,
              sign_in_error,
            })),
          })
        );
      }
    } catch (e) {
      this.error = (e as Error).message;
    } finally {
      this.busy = false;
    }
  }

  private async oauth(row: SignInTarget, scope: string): Promise<void> {
    const { authorize_token } = await request(
      scope + '/authorize-token',
      'POST'
    );
    location.assign(
      REST_API_PREFIX +
        '/mcp-servers/' +
        row.server_id +
        '/oauth/authorize?code=' +
        encodeURIComponent(authorize_token)
    );
  }

  private save(row: SignInTarget, form: HTMLFormElement): Promise<void> {
    const data = new FormData(form);
    const token = data.get('token');
    if (this.principalId) {
      return this.act(async () => {
        await request(this.path(row), 'PUT', {
          mode: this.choice,
          user_id: data.get('user_id'),
          token,
        });
        if (this.choice === 'service' && row.auth_type === 'oauth')
          await this.oauth(row, this.path(row));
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
                ${this.members[row.server_id]?.map((m) => html`<option value=${m.user_id}>${m.username}</option>`)}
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
      : memberConnection(row.state, row.sign_in_error).action;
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
    const row: SignInTarget = {
      server_id: server.id,
      name: server.name,
      auth_type: server.auth_type,
      state: server.member_connection_state ?? 'disconnected',
      sign_in_error: server.member_sign_in_error,
    };
    const member = memberConnection(row.state, row.sign_in_error);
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
    const service =
      assignment?.mode === 'service' && assignment.state
        ? memberConnection(assignment.state, assignment.sign_in_error)
        : null;
    const assignedState = service
      ? ' · ' + service.label
      : assignee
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
                : memberConnection(row.state, row.sign_in_error).label +
                  (row.state === 'connected' && row.provider_identity
                    ? ' as ' + row.provider_identity
                    : '')
            }${assignedState}</small
          >
        </div>
        ${
          service && !service.connected && row.auth_type === 'oauth'
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.act(() => this.oauth(row, this.path(row)))}
                >${service.action}</sl-button
              >`
            : nothing
        }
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
