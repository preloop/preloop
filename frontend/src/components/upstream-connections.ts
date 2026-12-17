import consoleStyles from '../styles/console-styles.css?inline';
import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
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
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/relative-time/relative-time.js';
import { confirmDialog, showToast } from './confirm-dialog';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id: string;
  mode: string;
  credential_kind?: 'oauth' | 'key' | null;
  sign_in_error?: string | null;
  user_id?: string;
  agent_id?: string;
  api_key_id?: string;
  principal_name?: string;
  consented_at?: string;
  state: string;
  provider_identity?: string;
  authorization_id?: string;
  last_used_at?: string;
  principal_id: string;
  kind: 'agent' | 'key';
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
const states: Record<string, string> = {
  connected: 'Connected',
  reconnect_required: 'Needs sign-in',
  rejected_key: 'Needs replacement',
  connecting: 'Sign-in in progress',
  disconnected: 'Not connected',
  unassigned: 'Unassigned',
  consent_required: 'Awaiting consent',
  confirmation_required: 'Confirm account',
  member_unavailable: 'Refused',
  assignment_required: 'Refused',
};

export function setupLink(kind: string, id: string, server: string): string {
  const target = encodeURIComponent(id);
  const query = 'assign=' + encodeURIComponent(server);
  return kind === 'agent'
    ? '/console/agents/' + target + '?tab=credentials&' + query
    : '/console/settings/api-keys/' + target + '?' + query;
}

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
  @state() private machines: Assignment[] = [];
  @state() private loading = true;
  @state() private admin = false;
  @state() private editing = '';
  @state() private choice = '';
  @state() private credentialKind: 'oauth' | 'key' = 'oauth';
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
      const machines: Assignment[] =
        this.serverId && rows.some((r) => r.can_administer)
          ? await request('/' + this.serverId + '/machines')
          : [];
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
      this.machines = machines;
      this.loading = false;
      this.admin = !all.length || all.some((r) => r.can_administer);
      this.members = members;
      this.assigned = assigned;
      if (!scroll) return;
      const params = new URLSearchParams(location.search);
      const target = params.get('connect');
      if (this.principalId) {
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
      if (this.principalId)
        showToast('Connection settings updated.', 'success');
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
    const signIn = data.get('method') === 'oauth';
    const secret = form.querySelector<HTMLInputElement>('input[name="token"]');
    if (secret) secret.value = '';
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
    const methods =
      this.principalId &&
      this.choice === 'service' &&
      row.auth_type === 'oauth';
    const signIn = methods && this.credentialKind === 'oauth';
    return html`<form
      class="row"
      @submit=${(e: SubmitEvent) => {
        e.preventDefault();
        void this.save(row, e.target as HTMLFormElement);
      }}
    >
      ${
        methods
          ? html`<fieldset
              class="methods"
              aria-label="Connection method"
              ?disabled=${this.busy}
            >
              <label
                ><input
                  type="radio"
                  name="method"
                  value="oauth"
                  .checked=${signIn}
                  @change=${() => (this.credentialKind = 'oauth')}
                />Sign in with a dedicated account</label
              >
              <label
                ><input
                  type="radio"
                  name="method"
                  value="key"
                  .checked=${!signIn}
                  @change=${() => (this.credentialKind = 'key')}
                />Use an API key</label
              >
            </fieldset>`
          : nothing
      }
      ${
        this.principalId
          ? html`<small
              >Anyone who can run this caller can use the selected provider
              permissions.
              ${
                this.choice === 'member'
                  ? 'The member must allow this request in Your connections.'
                  : signIn
                    ? 'Check the account before confirming. For a personal account, assign a member instead.'
                    : 'Use a restricted credential issued for this caller.'
              }</small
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
      ${(!this.principalId || this.choice === 'service') && !signIn ? html`<label> ${row.auth_type !== 'bearer' ? 'Restricted API key' : 'Provider token'}<input type="password" name="token" autocomplete="off" required /></label>` : nothing}
      <sl-button
        size="small"
        type="submit"
        variant="primary"
        ?loading=${this.busy}
        >${signIn ? 'Sign in' : this.choice === 'member' ? 'Request consent' : 'Save'}</sl-button
      >
      <sl-button size="small" @click=${() => (this.editing = '')}
        >Cancel</sl-button
      >
    </form>`;
  }

  private badge(state: string): TemplateResult {
    const label = states[state] || state;
    if (state === 'connected')
      return html`<sl-badge class="chip" pill variant="success"
        >${label}</sl-badge
      >`;
    if (state === 'disconnected' || state === 'unassigned')
      return html`<sl-badge class="chip" pill variant="neutral"
        >${label}</sl-badge
      >`;
    if (state === 'member_unavailable' || state === 'assignment_required')
      return html`<sl-badge class="chip" pill variant="danger"
        >${label}</sl-badge
      >`;
    return html`<sl-badge class="chip" pill variant="warning"
      >${label}</sl-badge
    >`;
  }

  private lastUse(value?: string): TemplateResult {
    return html`<small class="last"
      >Last use ·
      ${value ? html`<sl-relative-time date=${value}></sl-relative-time>` : 'Never'}</small
    >`;
  }

  private async disconnect(row: Connection): Promise<void> {
    if (
      await confirmDialog({
        title: 'Disconnect from ' + row.name + '?',
        message:
          'This caller will lose access. Its own credential will be removed from Preloop. Member sign-ins are kept.',
        detail: 'Revoke reusable credentials at the provider too.',
        variant: 'danger',
        confirmLabel: 'Disconnect',
      })
    )
      await this.act(() =>
        request(this.path(row), 'PUT', { mode: 'unassigned' })
      );
  }

  private async confirmAccount(row: Connection, a: Assignment): Promise<void> {
    if (
      await confirmDialog({
        title: 'Confirm dedicated account',
        message:
          row.name + ' · ' + (a.provider_identity || 'Identity unverified'),
        detail:
          'Confirm that this is a dedicated account. Anyone who can run this caller can use its provider permissions.',
        confirmLabel: 'Confirm account',
      })
    )
      await this.act(() =>
        request(this.path(row) + '/confirm', 'POST', {
          authorization_id: a.authorization_id,
        })
      );
  }

  private machine(
    row: Connection,
    a: Assignment,
    roster = false
  ): TemplateResult {
    const member =
      this.members[row.server_id]?.find((m) => m.user_id === a.user_id)
        ?.username || 'Member';
    const own = a.mode === 'service';
    const key = own && row.auth_type === 'oauth' && a.credential_kind === 'key';
    const personal = a.mode === 'personal';
    const empty = a.mode === 'unassigned';
    const state = a.state || 'disconnected';
    const pending = state === 'confirmation_required';
    const refused =
      state === 'member_unavailable' || state === 'assignment_required';
    const label = personal
      ? 'Signed-in member’s own connection'
      : own
        ? row.auth_type === 'oauth'
          ? key
            ? 'Own connection · API key'
            : 'Own connection · Dedicated account'
          : 'Own connection'
        : a.mode === 'owner'
          ? 'Legacy owner · no recorded consent'
          : a.mode === 'member'
            ? 'Assigned member · ' + member
            : roster
              ? 'Unassigned'
              : 'No connection assigned to this ' + this.kind;
    const retry =
      own &&
      !key &&
      row.auth_type === 'oauth' &&
      (state === 'reconnect_required' ||
        state === 'connecting' ||
        state === 'disconnected')
        ? memberConnection(state, a.sign_in_error)
        : null;
    const reason =
      state === 'consent_required'
        ? member + ' must allow this caller in Your connections.'
        : state === 'member_unavailable'
          ? 'The member is no longer active. Assign another member.'
          : state === 'assignment_required'
            ? 'This assignment no longer matches the caller.'
            : own &&
                !key &&
                row.auth_type === 'oauth' &&
                (pending || state === 'connected')
              ? a.provider_identity || 'Identity unverified'
              : !own &&
                  !empty &&
                  ['reconnect_required', 'disconnected'].includes(state)
                ? member + ' must reconnect in Your connections.'
                : own && state === 'reconnect_required'
                  ? a.sign_in_error && retry
                    ? retry.label
                    : 'The credential expired or was rejected.'
                  : '';
    const edit = (choice: string): void => {
      this.editing = row.server_id;
      this.choice = choice;
      this.credentialKind = key ? 'key' : 'oauth';
      void this.updateComplete.then(() =>
        this.renderRoot
          .querySelector<HTMLElement>('form input, form select, form sl-button')
          ?.focus()
      );
    };
    return html`<div
        class=${roster ? 'row machine roster' : 'row machine'}
        tabindex="-1"
        data-server=${row.server_id}
      >
        <div class="title">
          ${roster ? html`<a href=${setupLink(a.kind, a.principal_id, row.server_id)}>${a.principal_name}</a> · ${a.kind === 'agent' ? 'Agent' : 'API key'}` : html`<strong>${row.name}</strong>`}
          <small>${label}</small
          >${reason ? html`<small>${reason}</small>` : nothing}
        </div>
        ${this.badge(empty && !roster ? 'unassigned' : key && state === 'reconnect_required' ? 'rejected_key' : state)}
        ${this.lastUse(a.last_used_at)}
        ${
          roster || personal
            ? nothing
            : html`<div class="actions">
                ${pending ? html`<sl-button size="small" variant="primary" ?disabled=${this.busy} @click=${() => this.confirmAccount(row, a)}>Confirm account</sl-button>` : nothing}
                <sl-button
                  size="small"
                  variant=${empty ? 'primary' : 'default'}
                  ?disabled=${this.busy}
                  @click=${() => (retry ? this.act(() => this.oauth(row, this.path(row))) : edit('service'))}
                  >${retry?.action ?? (own ? (state === 'connected' || pending || key ? 'Replace' : 'Reconnect') : 'Use own connection')}</sl-button
                >
                ${retry ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => edit('service')}>Replace</sl-button>` : nothing}
                ${
                  state === 'connecting'
                    ? nothing
                    : html`<sl-button
                        size="small"
                        ?disabled=${this.busy}
                        @click=${() => edit('member')}
                        >${refused ? 'Review access' : !own && !empty ? 'Replace' : 'Assign member'}</sl-button
                      >`
                }
                ${empty ? nothing : html`<sl-button size="small" variant="text" ?disabled=${this.busy} @click=${() => this.disconnect(row)}>Disconnect</sl-button>`}
              </div>`
        }
      </div>
      ${!roster && this.editing === row.server_id ? this.editor(row) : nothing}`;
  }

  private action(row: SignInTarget): TemplateResult {
    return html`<sl-button
      size="small"
      ?disabled=${this.busy}
      @click=${() => {
        if (row.auth_type === 'oauth')
          return this.act(() => this.oauth(row, '/' + row.server_id));
        this.editing = row.server_id;
      }}
      >${memberConnection(row.state, row.sign_in_error).action}</sl-button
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
    if (this.principalId)
      return this.machine(row, this.assigned[row.server_id]);
    return html`<div class="row" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong>
          <small
            >${memberConnection(row.state, row.sign_in_error).label}${row.state === 'connected' && row.provider_identity ? ' as ' + row.provider_identity : ''}</small
          >
        </div>
        ${this.action(row)}
        ${row.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id, 'DELETE'))}>Disconnect</sl-button>` : nothing}
      </div>
      ${this.editing === row.server_id ? this.editor(row) : nothing}
      ${row.assignments
        ?.filter((a) => a.mode === 'member' && !a.consented_at)
        .map(
          (a) =>
            html`<p>
              Allow ${a.principal_name || a.agent_id || a.api_key_id} to use
              your ${row.name} connection?
              <sl-button
                size="small"
                @click=${() => this.act(() => request('/' + row.server_id + '/consent/' + a.id, 'POST'))}
                >Allow connection</sl-button
              >
            </p>`
        )}
      ${
        this.serverId && this.members[row.server_id]
          ? html`<h3>Members</h3>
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
                        <td>${this.badge(m.state)}</td>
                        <td>
                          ${m.last_used_at ? new Date(m.last_used_at).toLocaleString() : '—'}
                        </td>
                        <td>
                          ${m.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id + '/members/' + m.user_id, 'DELETE'))}>Revoke</sl-button>` : nothing}
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>
              <h3>Agents and keys</h3>
              ${this.machines.length ? this.machines.map((a) => this.machine(row, a, true)) : html`<small>No agents or keys available.</small>`}`
          : nothing
      }`;
  }

  render(): TemplateResult | typeof nothing {
    if (this.summary) return this.renderSummary(this.summary);
    if (
      !this.rows.length &&
      !this.error &&
      !(this.principalId && (this.admin || this.loading))
    )
      return nothing;
    const id = new URLSearchParams(location.search).get('assign');
    const waiting =
      this.principalId &&
      this.admin &&
      id &&
      !this.rows.some((r) => r.server_id === id);
    return html`<section>
      <h2>${this.principalId ? 'Upstream connections' : 'Your connections'}</h2>
      ${this.principalId && id && this.assigned[id]?.principal_name ? html`<p>${this.assigned[id].principal_name}</p>` : nothing}
      ${waiting ? html`<p>Apply the server’s change to individual connections first. <sl-button size="small" @click=${() => this.load()}>Refresh</sl-button></p>` : nothing}
      ${this.loading ? html`<p role="status">Loading connections…</p>` : nothing}
      ${this.rows.map((row) => this.row(row))}
      ${
        this.error
          ? html`<p role="alert">${this.error}</p>
              <sl-button size="small" @click=${() => this.load()}
                >Retry</sl-button
              >`
          : !this.loading && !this.rows.length
            ? 'No servers available.'
            : nothing
      }
    </section>`;
  }
}
