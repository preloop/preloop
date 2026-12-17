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
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type { MCPServer } from './mcp-server-card';
import {
  knownState,
  personalServer,
  signInError,
  memberConnection,
  watchPendingSignIns,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import { fetchWithAuth, type AuthFetchOptions } from '../api';
import { parseUTCDate } from '../utils/date';
import type { ApiKey } from '../types';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id?: string;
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
  grant_revision?: string;
  agent_key_header?: string;
  state: ConnectionState;
  sign_in_error?: string | null;
  can_administer: boolean;
  provider_identity?: string;
  assignments: Assignment[];
}
type SignInTarget = Pick<
  Connection,
  | 'server_id'
  | 'name'
  | 'auth_type'
  | 'state'
  | 'sign_in_error'
  | 'grant_revision'
  | 'agent_key_header'
>;

interface Member {
  user_id: string;
  username: string;
  state: ConnectionState;
  last_used_at?: string;
}

/** The effective machine can change while key detail is open. */
export function keyPrincipal(key: ApiKey): string | null {
  if (
    key.activity_status === 'revoked' ||
    (key.expires_at && !(parseUTCDate(key.expires_at).getTime() > Date.now()))
  )
    return null;
  if (key.runtime_principal_type === 'managed_agent') {
    if (
      !key.runtime_principal_id ||
      (key.managed_agent_id &&
        key.managed_agent_id !== key.runtime_principal_id)
    )
      return null;
    return key.runtime_principal_id;
  }
  return key.managed_agent_id || key.id;
}

const root = REST_API_PREFIX + '/upstream-connections';
type RequestGuards = Pick<AuthFetchOptions, 'signal' | 'isCurrent'>;

async function request(
  path: string,
  method = 'GET',
  body?: object,
  guards: RequestGuards = {}
) {
  const response = await fetchWithAuth(root + path, {
    method,
    passive: method === 'GET',
    ...guards,
    cache: 'no-store',
    ...(body
      ? {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  const expectedStatus =
    method === 'GET' || path.endsWith('/authorize-token') ? 200 : 204;
  if (reviewed && [404, 405, 409].includes(response.status))
    throw new ConnectionReviewUnavailable();
  if (response.status !== expectedStatus)
    throw new Error('Connection settings could not be saved or loaded.');
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Bound keys use the agent's current owner, which can differ from the key owner. */
async function agentOwner(
  id: string,
  signal: AbortSignal
): Promise<string | null> {
  const { agent } = await getAccountAgent(
    encodeURIComponent(id),
    { include: [], lightweight: true },
    signal
  );
  if (agent?.id !== id || agent.is_shared || agent.lifecycle_state !== 'active')
    throw Error('Agent unavailable.');
  return agent.owner_user_id ?? null;
}

@customElement('upstream-connections')
export class UpstreamConnections extends LitElement {
  /** Inventory summaries need no per-card requests. */
  @property({ attribute: false }) summary?: MCPServer;
  @property({ attribute: false }) inventory?: MCPServer[];
  @property() serverId = '';
  /** Home supplies one permitted provider, without loading the admin roster. */
  @property({ attribute: false }) personal?: Pick<
    Connection,
    'server_id' | 'name' | 'auth_type' | 'state'
  >;
  @property() principalId = '';
  @property() sourceKeyId = '';
  @property() kind: 'agent' | 'key' = 'agent';
  @property({ attribute: false }) ownerId?: string | null;
  /** A key or directory disclosure must still point at the same principal on save. */
  @property({ attribute: false }) checkBinding?: (
    signal: AbortSignal
  ) => Promise<boolean>;
  @property() sourceKey = '';
  @property({ type: Boolean }) embedded = false;
  @property({ attribute: false }) focusServer?: string;
  @state() private selectedMember = '';
  private currentOwner?: string | null;
  private lifetime = new AbortController();
  private release?: () => void;
  private disposed = false;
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
  @state() private loading = false;
  private generation = 0;

  private read = 0;
  @state() private retired = false;

  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      !this.summary &&
      this.rows.some((row) =>
        this.principalId
          ? this.assigned[row.server_id]?.mode === 'service' &&
            this.assigned[row.server_id]?.state === 'connecting'
          : row.state === 'connecting' &&
            !this.inventory?.some(
              (server) =>
                server.id === row.server_id &&
                server.member_connection_state === 'connecting'
            )
      ),
    async (signal) => {
      if (!this.busy && !this.editing) await this.load(false, signal);
    },
    () => {
      this.retired = true;
      this.reset();
    }
  );

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.reset();
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.retired = false;
    if (this.hasUpdated && !this.summary) void this.load();
  }

  private reset(): void {
    ++this.generation;
    this.clearRows();
    this.error = '';
    this.busy = false;
  }

  static styles = css`
    :host {
      display: block;
      overflow-wrap: anywhere;
      min-width: 0;
    }
    @media (max-width: 767px), (pointer: coarse) {
      sl-button {
        --sl-input-height-small: var(--target, 44px);
      }
    }
    .summary {
      display: inline-flex;
      flex-wrap: wrap;
      gap: var(--sl-spacing-x-small);
      align-items: center;
    }
    section {
      border: var(--console-card-border);
      border-radius: var(--sl-border-radius-large);
      background: var(--console-surface);
      padding: var(--sl-spacing-medium);
      margin: var(--sl-spacing-medium) 0;
    }
    :host([embedded]) section {
      border: 0;
      background: transparent;
      padding: 0;
      margin-block: var(--sl-spacing-small);
    }
    h2 {
      margin: 0 0 0.75rem;
      font-size: var(--console-text-card-title);
    }
    .row + .row {
      border-top: 1px solid var(--console-hairline);
    }
    form.row {
      align-items: flex-end;
    }
    .buttons {
      display: flex;
      gap: var(--sl-spacing-small);
    }
    @media (max-width: 767px), (pointer: coarse) {
      form label {
        flex: 1 1 100%;
      }
    }
    form label,
    select,
    input {
      min-width: 0;
      max-width: 100%;
    }
    select,
    input {
      min-height: var(--sl-input-height-small);
      height: var(--target, var(--sl-input-height-medium));
      box-sizing: border-box;
    }
    a {
      display: inline-flex;
      align-items: center;
      min-height: var(--target, 44px);
      color: var(--console-link-color);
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
      min-width: min(9rem, 100%);
      overflow-wrap: anywhere;
    }
    @media (max-width: 480px) {
      .title {
        flex-basis: 100%;
      }
    }
    small {
      display: block;
      font-size: var(--console-text-meta);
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
    .roster {
      overflow-x: auto;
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
      !changed.has('sourceKeyId') &&
      !changed.has('kind') &&
      !refreshed
    )
      return;

    this.reset();
    if (!this.summary && !this.retired) void this.load();
  }

  private clearRows(): void {
    this.rows = [];
    this.members = {};
    this.assigned = {};
    this.editing = '';
    this.choice = '';
  }

  private current(generation: number): boolean {
    return this.signInCurrent() && generation === this.generation;
  }

  private path(row: SignInTarget): string {
    return (
      '/' + row.server_id + '/assignments/' + this.kind + '/' + this.principalId
    );
  }

  private async checkKey(guards: RequestGuards = {}): Promise<void> {
    if (!this.sourceKeyId) return;
    const response = await fetchWithAuth(
      REST_API_PREFIX +
        '/auth/api-keys/' +
        encodeURIComponent(this.sourceKeyId),
      { cache: 'no-store', ...guards, passive: true }
    );
    const key: ApiKey | null = response.ok ? await response.json() : null;
    if (
      !key ||
      key.id !== this.sourceKeyId ||
      keyPrincipal(key) !== this.principalId ||
      (this.kind === 'key') !== (this.sourceKeyId === this.principalId)
    )
      throw new Error('Key assignment changed.');
  }

  private matchesTarget(binding: Assignment): boolean {
    return this.kind === 'agent'
      ? !binding.api_key_id &&
          (!binding.agent_id || binding.agent_id === this.principalId)
      : !binding.agent_id &&
          (!binding.api_key_id || binding.api_key_id === this.principalId);
  }

  private async load(scroll = true, signal?: AbortSignal): Promise<void> {
    const generation = this.generation;
    const read = ++this.read;
    const pending = this.rows
      .filter((row) => row.state === 'connecting')
      .map((row) => row.server_id);
    const current = () =>
      !signal?.aborted &&
      this.current(generation) &&
      read === this.read &&
      (scroll || (!this.busy && !this.editing));
    const guards = { signal, isCurrent: current };
    try {
      if (!current()) return;
      if (!scroll && this.sourceKeyId) await this.checkKey(guards);
      if (!current()) return;
      const all: Connection[] = await request('', 'GET', undefined, guards);
      if (!current()) return;
      const eligible =
        this.inventory &&
        new Set(
          this.inventory
            .filter(
              (server) =>
                personalServer(server) &&
                knownState(server.member_connection_state)
            )
            .map((server) => server.id)
        );
      const rows = all.filter(
        (r) =>
          (!eligible || eligible.has(r.server_id)) &&
          (!this.serverId || r.server_id === this.serverId) &&
          (!this.principalId || r.can_administer === true)
      );
      let machines: Assignment[] = [];
      if (
        this.serverId &&
        !this.principalId &&
        rows.some((r) => r.can_administer)
      ) {
        try {
          machines = await request(
            '/' + this.serverId + '/machines',
            'GET',
            undefined,
            guards
          );
        } catch {
          // A refused management read must not take away the personal grant.
          for (const row of rows) row.can_administer = false;
        }
        if (!current()) return;
      }
      const members: Record<string, Member[]> = {};
      const assigned: Record<string, Assignment> = {};
      if (rows.length && this.sourceKey && this.kind === 'agent') {
        const owner = await agentOwner(this.principalId, this.lifetime.signal);
        if (generation !== this.generation) return;
        this.currentOwner = owner;
      }
      let rosterUnavailable = false;
      await Promise.all(
        rows.map(async (row) => {
          row.sign_in_error = signInError(row.state, row.sign_in_error);
          if (row.state !== 'connected') delete row.provider_identity;
          if ((this.serverId || this.principalId) && row.can_administer) {
            try {
              members[row.server_id] = await request(
                '/' + row.server_id + '/members',
                'GET',
                undefined,
                guards
              );
            } catch (error) {
              if (this.principalId) throw error;
              row.can_administer = false;
            }
          }
          if (this.principalId && current()) {
            const assignment: Assignment = await request(
              this.path(row),
              'GET',
              undefined,
              guards
            );
            if (!current()) return;
            if (!this.matchesTarget(assignment))
              throw new Error('Assignment changed.');
            assignment.sign_in_error = signInError(
              assignment.state,
              assignment.sign_in_error
            );
            assigned[row.server_id] = assignment;
          }
        })
      );
      if (!current()) return;
      this.error = '';
      if (
        this.principalId &&
        !rows.length &&
        all.some((row) => row.can_administer === false)
      ) {
        this.error = 'Ask an account admin to check the provider assignment.';
      } else if (this.principalId && target && !match) {
        this.error =
          'Provider assignment unavailable. Check the service and your access.';
      } else if (requestedServer && !rows.length) {
        this.error = 'This provider connection is unavailable.';
      } else if (rosterUnavailable) {
        this.error = 'Could not load member connections.';
      }
      this.rows = rows;
      this.machines = machines;
      this.loading = false;
      this.admin = all.some((r) => r.can_administer === true);
      this.members = members;
      this.assigned = assigned;
      if (!scroll) {
        if (!this.principalId) this.publishStates(pending);
        return;
      }
      const params = new URLSearchParams(location.search);
      const target = params.get(this.principalId ? 'assign' : 'connect');
      if (target && !rows.some((r) => r.server_id === target)) {
        this.error = this.principalId
          ? 'Assignment unavailable. Ask an account administrator to check this connection.'
          : 'This connection is unavailable.';
      }
      if (target && rows.some((r) => r.server_id === target)) {
        await this.updateComplete;
        if (!current()) return;
        const row = this.renderRoot.querySelector<HTMLElement>(
          `[data-server="${CSS.escape(target)}"]`
        );
        row?.scrollIntoView({ block: 'center' });
        row
          ?.querySelector<HTMLElement>('sl-button')
          ?.focus({ preventScroll: true });
      }
    } catch {
      if (!current()) return;
      ++this.read;
      this.clearRows();
      if (!scroll && !this.principalId) this.publishStates(pending);
      this.error = 'Could not load connections. Refresh to try again.';
    }
  }

  private publishStates(previous: string[]): void {
    // A removed row or refused refresh cannot leave a previous grant
    // on the card. Only invalidate servers this panel represented.
    const states = new Map(this.rows.map((row) => [row.server_id, row]));
    this.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail: previous.map((server_id) => ({
          server_id,
          state: states.get(server_id)?.state ?? null,
          sign_in_error: states.get(server_id)?.sign_in_error ?? null,
        })),
      })
    );
  }

  private async act(work: () => Promise<unknown>): Promise<void> {
    if (this.busy || !this.signInCurrent()) return;
    ++this.read;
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
        this.publishStates(previous);
      }
    } catch {
      if (this.current(generation))
        this.error = 'Connection settings could not be saved or loaded.';
    } finally {
      if (this.current(generation)) this.busy = false;
    }
  }

  /** A service grant can outlive its assignment. Retry never assigns it again. */
  private async checkRetry(
    row: SignInTarget,
    current: () => boolean,
    expected?: Assignment
  ): Promise<boolean> {
    const guards = { isCurrent: current };
    if (this.sourceKeyId) await this.checkKey(guards);
    if (!current()) return false;
    const all: Connection[] = await request('', 'GET', undefined, guards);
    if (!current()) return false;
    const fresh = all.find((item) => item.server_id === row.server_id);
    if (!fresh || fresh.name !== row.name || fresh.auth_type !== 'oauth')
      return false;
    if (!this.principalId)
      return (
        fresh.state === row.state &&
        signInError(fresh.state, fresh.sign_in_error) ===
          signInError(row.state, row.sign_in_error)
      );
    if (fresh.can_administer !== true) return false;
    const assignment: Assignment = await request(
      this.path(row),
      'GET',
      undefined,
      guards
    );
    return (
      current() &&
      this.matchesTarget(assignment) &&
      assignment.mode === 'service' &&
      !!assignment.id &&
      (!expected ||
        (assignment.id === expected.id &&
          assignment.state === expected.state &&
          signInError(assignment.state, assignment.sign_in_error) ===
            expected.sign_in_error))
    );
  }

  private async oauth(
    row: SignInTarget,
    scope: string,
    expected?: Assignment
  ): Promise<void> {
    const generation = this.generation;
    const current = () =>
      this.current(generation) &&
      scope === (this.principalId ? this.path(row) : '/' + row.server_id);
    try {
      if (
        !current() ||
        !(await this.checkRetry(row, current, expected)) ||
        !current()
      )
        throw new Error('Connection changed.');
      const { authorize_token } = await request(
        scope + '/authorize-token',
        'POST',
        undefined,
        { isCurrent: current }
      );
      if (
        !current() ||
        !authorize_token ||
        !(await this.checkRetry(row, current, expected)) ||
        !current()
      )
        throw new Error('Connection changed.');
      location.assign(
        REST_API_PREFIX +
          '/mcp-servers/' +
          row.server_id +
          '/oauth/authorize?code=' +
          encodeURIComponent(authorize_token)
      );
    } catch (error) {
      if (this.current(generation)) {
        this.clearRows();
        if (!this.principalId)
          this.dispatchEvent(
            new CustomEvent('member-connections-changed', {
              bubbles: true,
              composed: true,
              detail: [{ server_id: row.server_id, state: null }],
            })
          );
      }
      throw error;
    }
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
    const method = this.credentialKind;
    const signIn =
      this.choice === 'service' &&
      row.auth_type === 'oauth' &&
      method === 'oauth';
    const secret = form.querySelector<HTMLInputElement>('input[name="token"]');
    if (secret) secret.value = '';
    if (this.principalId) {
      const generation = this.generation;
      const path = this.path(row);
      const mode = this.choice;
      const original = this.assigned[row.server_id];
      return this.act(async () => {
        try {
          if (this.sourceKeyId) await this.checkKey();
          if (!this.current(generation)) return;
          const all: Connection[] = await request('');
          if (!this.current(generation)) return;
          if (
            !all.some(
              (item) =>
                item.server_id === row.server_id &&
                item.can_administer === true &&
                item.name === row.name &&
                item.auth_type === row.auth_type
            )
          )
            throw new Error('Access changed.');
          const fresh: Assignment = await request(path);
          if (!this.current(generation)) return;
          if (
            !this.matchesTarget(fresh) ||
            fresh.mode !== original.mode ||
            fresh.id !== original.id ||
            fresh.user_id !== original.user_id ||
            fresh.consented_at !== original.consented_at
          )
            throw new Error('Assignment changed.');
          if (mode === 'member') {
            const members: Member[] = await request(
              '/' + row.server_id + '/members'
            );
            if (!this.current(generation)) return;
            if (!members.some((m) => m.user_id === data.get('user_id')))
              throw new Error('Member unavailable.');
          }
        } catch (error) {
          if (this.current(generation)) this.clearRows();
          throw error;
        }
        if (
          !form.isConnected ||
          this.editing !== row.server_id ||
          mode !== this.choice
        )
          return;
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

  private supportsKeys(row: SignInTarget): boolean {
    return (
      !!row.grant_revision &&
      !!row.agent_key_header &&
      this.assigned[row.server_id]?.credential_kind !== undefined
    );
  }

  private editor(row: SignInTarget): TemplateResult {
    const methods =
      this.principalId &&
      this.choice === 'service' &&
      row.auth_type === 'oauth';
    const signIn = methods && this.credentialKind === 'oauth';
    const supportsKeys = this.supportsKeys(row);
    const changeMethod = (next: 'key' | 'oauth'): void => {
      const input = this.renderRoot.querySelector<HTMLInputElement>(
        'input[name="token"]'
      );
      if (input) input.value = '';
      this.credentialKind = next;
    };
    return html`<form
      class="row"
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === 'Escape' && !this.busy) {
          e.stopPropagation();
          this.cancel(row);
        }
      }}
      @submit=${(e: SubmitEvent) => {
        e.preventDefault();
        void this.save(row, e.target as HTMLFormElement);
      }}
    >
      ${
        this.principalId
          ? html`<label
              >Use connection<select
                ?disabled=${this.busy}
                .value=${this.choice}
                @change=${(e: Event) => (this.choice = (e.target as HTMLSelectElement).value)}
              >
                <option value="unassigned">Unassigned</option>
                <option value="owner" ?disabled=${!this.ownerAvailable(row)}>
                  Agent or key owner
                </option>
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
      <div class="buttons">
        <sl-button
          size="small"
          type="submit"
          variant="primary"
          ?disabled=${(this.choice === 'member' && !this.selectedMember) || (this.choice === 'owner' && !this.ownerAvailable(row))}
          ?loading=${this.busy}
          >Save</sl-button
        >
        <sl-button
          size="small"
          ?disabled=${this.busy}
          @click=${() => this.cancel(row)}
          >Cancel</sl-button
        >
      </div>
      ${this.principalId && this.choice === 'member' ? html`<small>Saving requires fresh consent from the selected member.</small>` : nothing}
    </form>`;
  }

  private async cancel(row: SignInTarget): Promise<void> {
    this.editing = '';
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement>(
        `[data-server="${CSS.escape(row.server_id)}"] sl-button`
      )
      ?.focus();
  }

  private action(row: SignInTarget, assignment?: Assignment): TemplateResult {
    const label = this.principalId
      ? 'Assign connection'
      : memberConnection(row.state).action;
    return html`<sl-button
      size="small"
      ?disabled=${this.busy}
      @click=${() => {
        if (row.auth_type === 'oauth')
          return this.act(() => this.oauth(row, '/' + row.server_id));
        ++this.read;
        this.editing = row.server_id;
        this.choice = assignment?.mode || 'unassigned';
        this.selectedMember =
          assignment?.mode === 'member' &&
          this.members[row.server_id]?.some(
            (m) => m.user_id === assignment.user_id
          )
            ? assignment.user_id!
            : '';
        if (this.principalId)
          void this.updateComplete.then(() =>
            this.renderRoot
              .querySelector<HTMLSelectElement>('form select')
              ?.focus()
          );
      }}
      >${memberConnection(row.state, row.sign_in_error).action}</sl-button
    >`;
  }

  private renderSummary(server: MCPServer): TemplateResult {
    if (!personalServer(server) || !knownState(server.member_connection_state))
      return html`<span role="status">Unavailable</span>`;
    const row: SignInTarget = {
      server_id: server.id,
      name: server.name,
      auth_type: server.auth_type,
      state: server.member_connection_state,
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
              @sl-after-hide=${() => this.closeEditor()}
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
      assignment?.mode === 'service' &&
      assignment.id &&
      knownState(assignment.state)
        ? memberConnection(assignment.state, assignment.sign_in_error)
        : null;
    const assignedState = service
      ? ' · ' + service.label
      : assignment?.mode === 'service'
        ? ' · Status unavailable'
        : assignee
          ? ' · ' + memberConnection(assignee.state).label
          : '';
    if (this.principalId && assignment?.mode === 'personal') {
      return html`<div class="row" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong
          ><small>Signed-in member’s own connection${assignedState}</small>
        </div>
        ${this.editing === row.server_id && valid ? this.editor(row) : nothing}`;
    }
    return html`<div class="row" tabindex="-1" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong>
          <small
            >${memberConnection(row.state).label}${row.provider_identity ? ' as ' + row.provider_identity : ''}</small
          >
        </div>
        ${
          service && !service.connected && row.auth_type === 'oauth'
            ? html`<sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => this.act(() => this.oauth(row, this.path(row), assignment))}
                >${service.action}</sl-button
              >`
            : nothing
        }
        ${this.principalId || knownState(row.state) ? this.action(row, assignment) : nothing}
        ${!this.principalId && knownState(row.state) && row.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id, 'DELETE'))}>Disconnect</sl-button>` : nothing}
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
                          ${knownState(m.state) && m.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id + '/members/' + m.user_id, 'DELETE'))}>Revoke</sl-button>` : nothing}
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

  render() {
    if (this.retired) return nothing;
    if (this.summary) return this.renderSummary(this.summary);
    if (!this.rows.length && !this.error) {
      if (this.principalId && this.loading)
        return html`<sl-skeleton effect="none"></sl-skeleton>`;
      return this.embedded
        ? html`<small role="status"
            >No providers available for assignment.</small
          >`
        : nothing;
    }
    if (this.personal)
      return html`${this.rows.map((row) => this.row(row))}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}`;
    return html`<section>
      ${this.embedded ? nothing : html`<h2>${this.heading}</h2>`}
      ${this.sourceKey && this.kind === 'agent' && this.rows.length ? html`<small>This key uses the agent’s assignments. Changes apply to every key bound to the agent.</small>` : nothing}
      ${this.rows.map((row) => this.row(row))}${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    </section>`;
  }
}
