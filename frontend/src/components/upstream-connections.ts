import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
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
  state: string;
  can_administer: boolean;
  provider_identity?: string;
  assignments: Assignment[];
}
interface Member {
  user_id: string;
  username: string;
  state: string;
  last_used_at?: string;
}

const root = REST_API_PREFIX + '/upstream-connections';
const states: Record<string, string> = {
  connected: 'Connected',
  reconnect_required: 'Needs sign-in',
  connecting: 'Sign-in in progress',
  disconnected: 'Not connected',
};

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
  @property() serverId = '';
  /** Home supplies one permitted provider, without loading the admin roster. */
  @property({ attribute: false }) personal?: Pick<
    Connection,
    'server_id' | 'name' | 'auth_type' | 'state'
  >;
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

  protected updated(changed: PropertyValues<this>) {
    if (this.personal) {
      if (changed.has('personal'))
        this.rows = [
          { ...this.personal, can_administer: false, assignments: [] },
        ];
      return;
    }
    if (
      changed.has('serverId') ||
      changed.has('principalId') ||
      changed.has('kind')
    )
      void this.load();
  }

  private path(row: Connection) {
    return (
      '/' + row.server_id + '/assignments/' + this.kind + '/' + this.principalId
    );
  }

  private async load() {
    const generation = ++this.generation;
    try {
      const all: Connection[] = await request(
        this.serverId ? '?server_id=' + encodeURIComponent(this.serverId) : ''
      );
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
      this.rows = rows;
      this.members = members;
      this.assigned = assigned;
      const params = new URLSearchParams(location.search);
      const target = params.get('connect');
      if (this.principalId && this.kind === 'key') {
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
      if (this.personal)
        this.dispatchEvent(new CustomEvent('personal-connection-changed'));
      else await this.load();
    } catch (e) {
      this.error = (e as Error).message;
    } finally {
      this.busy = false;
    }
  }

  private async oauth(row: Connection, scope: string) {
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

  private save(row: Connection, form: HTMLFormElement) {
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

  private editor(row: Connection) {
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

  private row(row: Connection) {
    const assignment = this.assigned[row.server_id];
    if (this.principalId && assignment?.mode === 'personal') {
      return html`<div class="row" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong
          ><small>Signed-in member’s own connection</small>
        </div>
      </div>`;
    }
    const label = this.principalId
      ? 'Assign connection'
      : row.state === 'disconnected'
        ? 'Connect'
        : 'Reconnect';
    const assignee = this.members[row.server_id]?.find(
      (m) => m.user_id === assignment?.user_id
    );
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
                    )[assignment?.mode] ||
                    (this.kind === 'key'
                      ? 'No connection assigned to this key'
                      : 'Unassigned')
                : (states[row.state] || row.state) +
                  (row.provider_identity ? ' as ' + row.provider_identity : '')
            }</small
          >
        </div>
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => {
            if (!this.principalId && row.auth_type === 'oauth')
              return this.act(() => this.oauth(row, '/' + row.server_id));
            this.editing = row.server_id;
            this.choice = assignment?.mode || 'unassigned';
          }}
          >${label}</sl-button
        >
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
                        <td>${states[m.state]}</td>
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
    if (!this.rows.length && !this.error) return nothing;
    if (this.personal)
      return html`${this.rows.map((row) => this.row(row))}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
    return html`<section>
      <h2>${this.principalId ? 'Upstream connections' : 'Your connections'}</h2>
      ${this.rows.map((row) => this.row(row))}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    </section>`;
  }
}
