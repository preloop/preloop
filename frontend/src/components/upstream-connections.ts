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
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import type { MCPServer } from './mcp-server-card';
import {
  knownState,
  personalServer,
  signInError,
  verifySignInViewer,
  temporarySignInFailure,
  watchPendingSignIns,
  memberConnection,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import { currentConsoleSession } from '../console-session';
import {
  ApiError,
  fetchWithAuth,
  getAccountAgent,
  type AuthFetchOptions,
} from '../api';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id?: string;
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
async function request<T = void>(
  path: string,
  method = 'GET',
  body?: object,
  signal?: AbortSignal,
  isCurrent?: AuthFetchOptions['isCurrent']
): Promise<T> {
  const response = await fetchWithAuth(root + path, {
    method,
    signal,
    isCurrent,
    passive: method === 'GET',
    cache: 'no-store',
    ...(body
      ? {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  if (!response.ok)
    throw new ApiError(
      'Connection settings could not be saved or loaded.',
      response.status
    );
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
  @property({ attribute: false }) personal?: SignInTarget;
  @property() principalId = '';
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
  @state() private reviewedAssignment?: string;
  private currentOwner?: string | null;
  private lifetime = new AbortController();
  private disposed = false;
  @state() private rows: Connection[] = [];
  @state() private members: Record<string, Member[]> = {};
  @state() private assigned: Record<string, Assignment> = {};
  @state() private editing = '';
  @state() private choice = '';
  @state() private error = '';
  @state() private busy = false;
  @state() private loading = false;
  private generation = 0;

  /** A passive refresh must never replace a draft or an explicit operation. */
  get interactionActive(): boolean {
    return this.busy || !!this.editing;
  }

  private read = 0;
  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      !this.summary &&
      !this.disposed &&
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
      if (!this.busy && !this.editing && !this.loading) await this.load(signal);
    },
    () => {
      this.disposed = true;
      this.clear();
    }
  );

  private current(generation: number): boolean {
    return (
      generation === this.generation && !this.disposed && this.signInCurrent()
    );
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
    if (
      ![
        'summary',
        'personal',
        'inventory',
        'serverId',
        'principalId',
        'kind',
        'sourceKey',
        'ownerId',
        'focusServer',
      ].some((key) => changed.has(key as keyof UpstreamConnections))
    )
      return;
    if (this.disposed || !this.isConnected) return;
    const prior = changed.get('summary');
    if (
      prior &&
      this.summary &&
      this.interactionActive &&
      ![
        'serverId',
        'principalId',
        'kind',
        'sourceKey',
        'ownerId',
        'focusServer',
      ].some((key) => changed.has(key as keyof UpstreamConnections)) &&
      prior.id === this.summary.id &&
      prior.name === this.summary.name &&
      prior.auth_type === this.summary.auth_type &&
      prior.url === this.summary.url &&
      personalServer(this.summary) &&
      knownState(this.summary.member_connection_state)
    )
      return;
    if (
      this.interactionActive &&
      changed.size === 1 &&
      changed.has('inventory')
    ) {
      const inventory = this.inventory;
      if (
        inventory &&
        this.rows.every((row) =>
          inventory.some(
            (server) =>
              server.id === row.server_id &&
              personalServer(server) &&
              knownState(server.member_connection_state) &&
              server.auth_type === row.auth_type &&
              server.name === row.name
          )
        )
      )
        return;
    }
    if (
      changed.size === 1 &&
      changed.has('personal') &&
      this.personal &&
      JSON.stringify(changed.get('personal')) === JSON.stringify(this.personal)
    )
      return;
    this.clear();
    this.lifetime = new AbortController();
    this.currentOwner = this.ownerId;
    if (this.summary) return;
    if (this.personal) {
      if (!this.personal.server_id || !knownState(this.personal.state)) {
        this.error = 'This provider connection is unavailable.';
        return;
      }
      this.rows = [
        { ...this.personal, can_administer: false, assignments: [] },
      ];
      return;
    }
    void this.load();
  }

  connectedCallback(): void {
    super.connectedCallback();
    this.disposed = false;
    if (this.hasUpdated) this.requestUpdate('principalId');
  }

  private clear(): void {
    this.generation++;
    this.lifetime.abort();
    this.reviewedAssignment = undefined;
    this.error = this.editing = this.choice = this.selectedMember = '';
    this.rows = [];
    this.members = {};
    this.assigned = {};
    this.loading = this.busy = false;
  }

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  private ownerAvailable(row: SignInTarget): boolean {
    return (
      this.currentOwner === undefined ||
      this.members[row.server_id]?.some((m) => m.user_id === this.currentOwner)
    );
  }

  private validAssignment(a: Assignment): boolean {
    return (
      !!a &&
      ['owner', 'member', 'service', 'personal', 'unassigned'].includes(
        a.mode
      ) &&
      (this.kind === 'key'
        ? !a.agent_id && (!a.api_key_id || a.api_key_id === this.principalId)
        : a.mode !== 'personal' &&
          !a.api_key_id &&
          (!a.agent_id || a.agent_id === this.principalId))
    );
  }

  private path(row: SignInTarget): string {
    return (
      '/' + row.server_id + '/assignments/' + this.kind + '/' + this.principalId
    );
  }

  private reportRead(): void {
    if (this.serverId && !this.principalId) {
      this.dispatchEvent(
        new CustomEvent('member-connection-read', {
          detail: {
            state: this.rows[0]?.state ?? null,
            sign_in_error: this.rows[0]?.sign_in_error ?? null,
          },
        })
      );
    }
  }

  private async load(poll?: AbortSignal): Promise<void> {
    const generation = this.generation;
    const read = ++this.read;
    const signal = poll
      ? AbortSignal.any([poll, this.lifetime.signal])
      : this.lifetime.signal;
    const current = () =>
      generation === this.generation &&
      read === this.read &&
      !signal.aborted &&
      (!poll || (!this.busy && !this.editing && this.current(generation)));
    const previous = this.rows.map((r) => r.server_id);
    if (!poll) this.loading = true;
    try {
      if (poll) {
        await verifySignInViewer(signal);
        if (!current()) return;
        if (this.checkBinding && !(await this.checkBinding(signal)))
          throw new Error('Assignment changed.');
        if (!current()) return;
      }
      const requestedServer =
        this.personal?.server_id ||
        this.serverId ||
        this.summary?.id ||
        (this.principalId && this.focusServer);
      const all = await request<Connection[]>(
        requestedServer
          ? '?server_id=' + encodeURIComponent(requestedServer)
          : '',
        'GET',
        undefined,
        signal,
        current
      );
      if (!current()) return;
      const eligible =
        !this.principalId &&
        this.inventory?.filter(
          (s) => personalServer(s) && knownState(s.member_connection_state)
        );
      const rows = all.filter(
        (r) =>
          !!r.server_id &&
          (!eligible || eligible.some((s) => s.id === r.server_id)) &&
          (!requestedServer || r.server_id === requestedServer) &&
          (this.principalId ? r.can_administer === true : knownState(r.state))
      );
      const members: Record<string, Member[]> = {};
      const assigned: Record<string, Assignment> = {};
      if (
        rows.length &&
        (this.sourceKey || (poll && this.currentOwner !== undefined)) &&
        this.kind === 'agent'
      ) {
        const owner = await agentOwner(this.principalId, signal);
        if (!current()) return;
        if (poll && owner !== this.currentOwner)
          throw new Error('Owner changed.');
        this.currentOwner = owner;
      }
      let rosterUnavailable = false;
      await Promise.all(
        rows.map(async (row) => {
          row.sign_in_error = signInError(row.state, row.sign_in_error);
          if (row.state !== 'connected') delete row.provider_identity;
          if (this.personal) {
            row.can_administer = false;
            row.assignments = [];
          }
          if ((this.serverId || this.principalId) && row.can_administer) {
            try {
              members[row.server_id] = await request<Member[]>(
                '/' + row.server_id + '/members',
                'GET',
                undefined,
                signal,
                current
              );
            } catch (error) {
              // Personal controls depend on the self read alone. Assignment
              // editing also needs an authorized, current member list.
              if (this.principalId) throw error;
              rosterUnavailable = true;
            }
          }
          if (!current()) return;
          if (this.principalId) {
            const binding = await request<Assignment>(
              this.path(row),
              'GET',
              undefined,
              signal,
              current
            );
            if (!current()) return;
            binding.sign_in_error = signInError(
              binding.state,
              binding.sign_in_error
            );
            assigned[row.server_id] = binding;
          }
        })
      );
      if (!current()) return;
      const params = new URLSearchParams(location.search);
      const target = this.principalId
        ? (this.focusServer ?? params.get('assign'))
        : params.get('connect');
      const match = rows.find((row) => row.server_id === target);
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
      } else if (
        (requestedServer && !rows.length) ||
        (!this.principalId &&
          target &&
          !match &&
          !this.serverId &&
          !this.personal)
      ) {
        this.error = 'This provider connection is unavailable.';
      } else if (rosterUnavailable) {
        this.error = 'Could not load member connections.';
      }
      this.rows = rows;
      this.members = members;
      this.assigned = assigned;
      this.reportRead();
      if (poll) {
        this.reportPoll(previous);
        return;
      }
      if (
        target &&
        match &&
        (!this.principalId ||
          (this.validAssignment(assigned[target]) &&
            assigned[target].mode !== 'personal'))
      ) {
        await this.updateComplete;
        if (!current()) return;
        const match = this.renderRoot.querySelector<HTMLElement>(
          `[data-server="${CSS.escape(target)}"]`
        );
        match?.focus({ preventScroll: true });
        match?.scrollIntoView({ block: 'center' });
      }
    } catch (e) {
      if (poll && temporarySignInFailure(e)) return;
      if (current()) {
        this.rows = [];
        this.members = {};
        this.assigned = {};
        this.error = this.principalId
          ? 'Provider assignment unavailable. Check the binding and your access, then reload.'
          : 'Connection settings could not be loaded.';
        this.reportRead();
        if (poll) this.reportPoll(previous);
      }
    } finally {
      if (!poll && current()) this.loading = false;
    }
  }

  private reportPoll(previous: string[]): void {
    if (this.personal) {
      if (this.rows[0]?.state === 'connecting') return;
      this.dispatchEvent(
        new CustomEvent('personal-connection-read', {
          detail: this.rows[0] ?? null,
        })
      );
    } else if (!this.principalId && !this.serverId)
      this.publishStates(previous);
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
    if (this.busy || !this.isConnected || this.disposed) return;
    ++this.read;
    const previous = this.summary
      ? [this.summary.id]
      : this.rows.map((row) => row.server_id);
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const result = await work();
      if (generation !== this.generation || result === 'redirect') return;
      this.editing = '';
      if (this.personal) {
        this.dispatchEvent(new CustomEvent('personal-connection-changed'));
        return;
      }
      this.rows = [];
      this.members = {};
      this.assigned = {};
      await this.load();
      if (generation !== this.generation) return;
      if (this.principalId) {
        this.dispatchEvent(new Event('assignment-changed'));
      } else {
        this.publishStates(previous);
      }
    } catch (e) {
      if (generation === this.generation) {
        if (this.principalId) {
          this.editing = this.choice = this.selectedMember = '';
          this.rows = [];
          this.members = {};
          this.assigned = {};
          this.error =
            'Could not confirm the provider assignment. Reload to check the connection and your access.';
        } else this.error = 'Connection settings could not be saved or loaded.';
      }
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  /** Recheck the chosen provider and assignee before replacing a delegation.
   * Reassignment resets consent, even for the same member. */
  private async unchanged(
    row: SignInTarget,
    memberId: string
  ): Promise<boolean> {
    const signal = this.lifetime.signal;
    const before = this.assigned[row.server_id];
    const path = this.path(row);
    const [services, roster, assignment, owner, bound] = await Promise.all([
      request<Connection[]>(
        '?server_id=' + encodeURIComponent(row.server_id),
        'GET',
        undefined,
        signal
      ),
      request<Member[]>(
        '/' + row.server_id + '/members',
        'GET',
        undefined,
        signal
      ),
      request<Assignment>(path, 'GET', undefined, signal),
      this.kind === 'agent' && this.currentOwner !== undefined
        ? agentOwner(this.principalId, signal)
        : this.currentOwner,
      this.checkBinding?.(signal) ?? true,
    ]);
    const provider = services.find((s) => s.server_id === row.server_id);
    const member = (rows: Member[], id: string) =>
      rows.find((m) => m.user_id === id);
    const sameMember = (id: string): boolean => {
      const current = member(roster, id);
      const old = member(this.members[row.server_id], id);
      return (
        !!current &&
        current.username === old?.username &&
        current.state === old.state
      );
    };
    return (
      !signal.aborted &&
      bound &&
      owner === this.currentOwner &&
      provider?.can_administer === true &&
      provider.name === row.name &&
      provider.auth_type === row.auth_type &&
      this.validAssignment(assignment) &&
      assignment.mode === before.mode &&
      assignment.id === before.id &&
      assignment.user_id === before.user_id &&
      assignment.consented_at === before.consented_at &&
      (!memberId || sameMember(memberId)) &&
      (this.choice !== 'owner' ||
        owner === undefined ||
        (!!owner && sameMember(owner)))
    );
  }

  /** A service grant can outlive its assignment. Retry never assigns it again. */
  private async checkRetry(
    row: SignInTarget,
    current: () => boolean,
    expected?: Assignment
  ): Promise<boolean> {
    const signal = this.lifetime.signal;
    await verifySignInViewer(signal);
    if (!current()) return false;
    if (this.checkBinding && !(await this.checkBinding(signal))) return false;
    if (!current()) return false;
    if (
      this.kind === 'agent' &&
      this.principalId &&
      this.currentOwner !== undefined &&
      (await agentOwner(this.principalId, signal)) !== this.currentOwner
    )
      return false;
    if (!current()) return false;
    const all = await request<Connection[]>(
      '?server_id=' + encodeURIComponent(row.server_id),
      'GET',
      undefined,
      signal,
      current
    );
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
    const assignment = await request<Assignment>(
      this.path(row),
      'GET',
      undefined,
      signal,
      current
    );
    return (
      current() &&
      this.validAssignment(assignment) &&
      assignment.mode === 'service' &&
      !!assignment.id &&
      (!expected ||
        (assignment.id === expected.id &&
          assignment.agent_id === expected.agent_id &&
          assignment.api_key_id === expected.api_key_id &&
          assignment.state === expected.state &&
          signInError(assignment.state, assignment.sign_in_error) ===
            expected.sign_in_error))
    );
  }

  private async oauth(
    row: SignInTarget,
    scope: string,
    expected?: Assignment
  ): Promise<'redirect'> {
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
      const { authorize_token } = await request<{ authorize_token: string }>(
        scope + '/authorize-token',
        'POST',
        undefined,
        this.lifetime.signal,
        current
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
      return 'redirect';
    } catch (error) {
      if (this.current(generation)) {
        this.rows = [];
        this.members = {};
        this.assigned = {};
        if (!this.principalId && !this.personal)
          this.publishStates([row.server_id]);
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
    if (this.principalId) {
      const generation = this.generation;
      const path = this.path(row);
      const mode = this.choice;
      const member = mode === 'member' ? this.selectedMember : '';
      if (
        !this.isConnected ||
        !form.isConnected ||
        this.editing !== row.server_id ||
        (mode === 'owner' && !this.ownerAvailable(row)) ||
        (mode === 'member' && (!member || member !== data.get('user_id')))
      )
        return Promise.resolve();
      return this.act(async () => {
        if (!(await this.unchanged(row, member)))
          throw Error('Assignment changed');
        if (
          generation !== this.generation ||
          mode !== this.choice ||
          !form.isConnected
        )
          return;
        await request(
          path,
          'PUT',
          {
            mode,
            user_id: member || null,
            token,
          },
          this.lifetime.signal
        );
        if (
          generation === this.generation &&
          mode === 'service' &&
          row.auth_type === 'oauth'
        )
          return this.oauth(row, path);
      });
    }
    return this.act(() =>
      request('/' + row.server_id + '/token', 'PUT', { token })
    );
  }

  private editor(row: SignInTarget): TemplateResult {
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
              >Member<select
                name="user_id"
                required
                ?disabled=${this.busy}
                @change=${(e: Event) => (this.selectedMember = (e.target as HTMLSelectElement).value)}
              >
                <option value="" ?selected=${!this.selectedMember}>
                  Choose a member
                </option>
                ${this.members[row.server_id]?.map((m) => html`<option value=${m.user_id} ?selected=${this.selectedMember === m.user_id}>${m.username}</option>`)}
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
      : memberConnection(row.state, row.sign_in_error).action;
    return html`<sl-button
      size="small"
      ?disabled=${this.busy}
      @click=${() => {
        if (!this.principalId && row.auth_type === 'oauth')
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
      >${label}</sl-button
    >`;
  }

  private renderSummary(server: MCPServer): TemplateResult {
    if (
      server.is_shared ||
      server.status === 'disabled' ||
      server.connection_mode !== 'per_member'
    )
      return html``;
    if (!knownState(server.member_connection_state))
      return html`<span role="status">Status unavailable</span>`;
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
      ${!member.connected ? this.action(row) : nothing}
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
    if (this.principalId) {
      const valid = this.validAssignment(assignment);
      const service =
        valid &&
        assignment.mode === 'service' &&
        assignment.id &&
        knownState(assignment.state)
          ? memberConnection(assignment.state, assignment.sign_in_error)
          : null;
      // A stale key return must not offer to restart a different agent grant.
      const reviewAgent =
        this.sourceKey &&
        this.kind === 'agent' &&
        this.focusServer === row.server_id &&
        this.reviewedAssignment !== assignment?.id;
      const state = memberConnection(assignee?.state).label;
      const owner = this.currentOwner;
      let description = 'Provider assignment unavailable.';
      if (valid) {
        switch (assignment.mode) {
          case 'personal':
            description = 'Signed-in member’s own connection · ' + state;
            break;
          case 'member':
            description = assignee
              ? assignee.username +
                (assignment.consented_at
                  ? ' · consent recorded'
                  : ' · awaiting consent') +
                ' · ' +
                state
              : 'Named member unavailable. Choose another member.';
            break;
          case 'owner':
            description =
              'Owner connection · ' +
              (owner === undefined
                ? 'Status unavailable'
                : !owner
                  ? 'Owner unavailable'
                  : owner !== assignment.user_id
                    ? 'Owner changed. Review the assignment.'
                    : !assignee
                      ? 'Member unavailable'
                      : state);
            break;
          case 'service':
            description =
              'Dedicated service connection · ' +
              (service?.label ?? 'Status unavailable');
            break;
          case 'unassigned':
            description = 'No connection assigned';
        }
      }
      return html`<div class="row" tabindex="-1" data-server=${row.server_id}>
          <div class="title">
            <strong>${row.name}</strong
            ><small role=${valid ? 'status' : 'alert'}>${description}</small>
          </div>
          ${
            service && !service.connected && row.auth_type === 'oauth'
              ? reviewAgent
                ? html`<sl-button
                    size="small"
                    ?disabled=${this.busy || !!this.editing}
                    @click=${async () => {
                      this.reviewedAssignment = assignment.id;
                      await this.updateComplete;
                      this.renderRoot
                        .querySelector<HTMLElement>('[data-service-sign-in]')
                        ?.focus();
                    }}
                    >Review agent sign-in</sl-button
                  >`
                : html`<sl-button
                    data-service-sign-in
                    size="small"
                    ?disabled=${this.busy || !!this.editing}
                    @click=${() => this.act(() => this.oauth(row, this.path(row), assignment))}
                    >${service.action}</sl-button
                  >`
              : nothing
          }
          ${valid && assignment.mode !== 'personal' ? this.action(row, assignment) : nothing}
          ${
            valid &&
            assignment.mode === 'personal' &&
            assignment.user_id &&
            assignment.user_id ===
              currentConsoleSession()?.cache.scope.effectivePerson &&
            assignee &&
            knownState(assignee.state) &&
            assignee.state !== 'connected'
              ? html`<a
                  href=${'/console/tools?connect=' + encodeURIComponent(row.server_id)}
                  >Check my provider sign-in</a
                >`
              : nothing
          }
        </div>
        ${this.editing === row.server_id && valid ? this.editor(row) : nothing}`;
    }
    return html`<div class="row" tabindex="-1" data-server=${row.server_id}>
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
              <div class="roster">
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
                </table>
              </div>`
          : nothing
      }`;
  }

  private get heading(): string {
    if (!this.principalId) return 'Your connections';
    if (this.kind === 'agent') return 'Agent provider assignments';
    return this.rows.length &&
      this.rows.every(
        (row) => this.assigned[row.server_id]?.mode === 'personal'
      )
      ? 'Personal provider sign-ins'
      : 'Key provider assignments';
  }

  render(): TemplateResult | typeof nothing {
    if (this.disposed || this.lifetime.signal.aborted) return nothing;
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
