import { memberName } from '../utils/member-name';
import { disclose } from '../console-motion';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from '../utils/console-auth-identity';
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
  verifySignInViewer,
  temporarySignInFailure,
  watchPendingSignIns,
  memberConnection,
  registerClientAgain,
  signInGuidance,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import { currentConsoleSession } from '../console-session';
import {
  ApiError,
  ConnectionReviewUnavailable,
  fetchWithAuth,
  getAccountAgent,
  type AuthFetchOptions,
} from '../api';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/relative-time/relative-time.js';
import { confirmDialog, showToast } from './confirm-dialog';
import { REST_API_PREFIX } from '../api-path';

interface Assignment {
  id: string | null;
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

export type MemberStatus = Pick<Connection, 'server_id' | 'sign_in_error'> & {
  state: ConnectionState | null;
};

function matchesService(server: MCPServer, row: Connection): boolean {
  return (
    server.id === row.server_id &&
    server.name === row.name &&
    server.auth_type === row.auth_type &&
    // The self endpoint omits the revision for non-administrators.
    (row.grant_revision == null || row.grant_revision === server.grant_revision)
  );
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
  display_name?: string | null;
  state: ConnectionState;
  last_used_at?: string;
  expired_attempts?: number;
}

const root = REST_API_PREFIX + '/upstream-connections';
const states: Record<string, string> = {
  connected: 'Connected',
  reconnect_required: 'Needs sign-in',
  connecting: 'Sign-in in progress',
  disconnected: 'Not connected',
  unassigned: 'Unassigned',
  unavailable: 'Status unavailable',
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

class SignInInterrupted extends Error {}

function reviewedAssignment(
  row: SignInTarget,
  assignment: Assignment
): { expected_assignment_id: string | null; expected_grant_revision: string } {
  if (
    !row.grant_revision ||
    (assignment.mode === 'unassigned' ? assignment.id !== null : !assignment.id)
  )
    throw new ConnectionReviewUnavailable();
  return {
    expected_assignment_id: assignment.id,
    expected_grant_revision: row.grant_revision,
  };
}

async function request<T = void>(
  path: string,
  method = 'GET',
  body?: object,
  signal?: AbortSignal,
  isCurrent?: AuthFetchOptions['isCurrent']
): Promise<T> {
  const reviewed = path.includes('/reviewed');
  const response = await fetchWithAuth(root + path, {
    method,
    signal,
    isCurrent,
    passive: method === 'GET',
    retryAuth:
      method === 'GET' ||
      (method === 'PUT' &&
        body != null &&
        'mode' in body &&
        body.mode === 'member'),
    noReplay: method !== 'GET',
    ...(method === 'GET' ? {} : { redirect: 'error' as const }),
    cache: 'no-store',
    ...(body
      ? {
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
      : {}),
  });
  const status =
    method === 'GET' || path.endsWith('/authorize-token') ? 200 : 204;
  if (reviewed && [404, 405, 409].includes(response.status))
    throw new ConnectionReviewUnavailable();
  if (response.status !== status)
    throw new ApiError(
      'Connection settings could not be saved or loaded.',
      response.status
    );
  return response.status === 204
    ? (response.headers.get('X-Assignment-Id') as T)
    : response.json();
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
  /** Return the exact inventory updated by this list's own read. */
  @property({ attribute: false }) reconcileMembers?: (
    inventory: MCPServer[],
    states: MemberStatus[]
  ) => MCPServer[] | undefined;
  private reflectedInventory?: MCPServer[];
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
  @state() private credentialKind: 'key' | 'oauth' = 'oauth';
  @state() private selectedMember = '';
  @state() private reviewedAssignment?: string | null;
  private currentOwner?: string | null;
  private lifetime = new AbortController();
  private disposed = false;
  private membership: string | null = null;
  @state() private rows: Connection[] = [];
  @state() private members: Record<string, Member[]> = {};
  @state() private assigned: Record<string, Assignment> = {};
  @state() private machines: Assignment[] = [];
  @state() private editing = '';
  @state() private choice = '';
  @state() private error = '';
  @state() private busy = false;
  @state() private loading = false;
  @state() private reviewBlocked = false;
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
      (this.machines.some(
        (a) => a.mode === 'service' && a.state === 'connecting'
      ) ||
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
        )),
    async (signal) => {
      if (!this.busy && !this.editing && !this.loading) await this.load(signal);
    },
    () => {
      this.disposed = true;
      this.clear();
    }
  );

  private current(generation: number): boolean {
    if (
      generation !== this.generation ||
      this.disposed ||
      !this.signInCurrent()
    )
      return false;
    if (this.membership === getConsoleAuthIdentity()) return true;
    this.disposed = true;
    this.clear();
    return false;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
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
          --target: 44px;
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
      .methods {
        min-width: 0;
        overflow-wrap: anywhere;
        display: flex;
        flex-wrap: wrap;
        gap: 0.75rem 1.5rem;
        width: 100%;
        border: 0;
        margin: 0;
        padding: 0;
      }
      .methods label {
        display: flex;
        align-items: center;
        cursor: pointer;
      }
      .methods input {
        margin: 0 0.25rem 0 0;
        accent-color: var(--sl-color-primary-600);
      }
      form label,
      form select {
        min-width: 0;
        max-width: 100%;
      }
      form small {
        width: 100%;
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
      .machine {
        border-top: 1px solid var(--console-hairline);
        padding: 0.8rem 0;
        overflow-wrap: anywhere;
      }
      .actions {
        display: flex;
        flex-wrap: wrap;
        gap: 0.45rem;
      }
      .last {
        min-width: 8rem;
      }
      .guidance {
        flex-basis: 100%;
        max-width: 60ch;
        margin-top: var(--sl-spacing-2x-small);
      }
      @media (min-width: 965px) {
        .machine {
          display: grid;
          grid-template-columns: minmax(9rem, 1fr) 9rem 10rem minmax(0, 22rem);
        }
        .machine.roster {
          grid-template-columns: minmax(9rem, 1fr) 9rem 10rem;
        }
        .actions {
          justify-content: flex-end;
        }
      }
      .machine:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
      }
      @media (max-width: 640px) {
        .title,
        .actions {
          flex-basis: 100%;
        }
        table,
        tbody,
        tr,
        td {
          display: block;
        }
        tr {
          border-top: 1px solid var(--console-hairline);
        }
        thead {
          display: none;
        }
      }
    `,
  ];
  private readonly refreshTarget = (): void => {
    const target =
      this.focusServer || new URLSearchParams(location.search).get('assign');
    if (
      this.principalId &&
      target &&
      !this.busy &&
      !this.loading &&
      !this.disposed &&
      !this.editing &&
      !this.rows.some((row) => row.server_id === target)
    )
      void this.load();
  };

  protected willUpdate(changed: PropertyValues<this>): void {
    // A genuinely fresh inventory must recheck identity, even with equal states.
    const reflected =
      this.inventory && this.inventory === this.reflectedInventory;
    if (changed.has('inventory')) this.reflectedInventory = undefined;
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
      ].some(
        (key) =>
          changed.has(key as keyof UpstreamConnections) &&
          !(key === 'inventory' && reflected)
      )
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
      prior.grant_revision === this.summary.grant_revision &&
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
              matchesService(server, row) &&
              personalServer(server) &&
              knownState(server.member_connection_state)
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
    this.membership = getConsoleAuthIdentity();
    window.addEventListener('focus', this.refreshTarget);
    if (this.hasUpdated) this.requestUpdate('principalId');
  }

  private closeEditor(): void {
    const input = this.renderRoot.querySelector<HTMLInputElement>(
      'input[name="token"]'
    );
    if (input) input.value = '';
    this.editing = '';
    this.reviewBlocked = false;
    this.choice = '';
    this.credentialKind = 'oauth';
  }

  private clear(): void {
    this.generation++;
    this.reflectedInventory = undefined;
    this.lifetime.abort();
    this.reviewedAssignment = undefined;
    this.clearRows();
    this.error = '';
    this.loading = this.busy = false;
  }

  private clearRows(): void {
    this.closeEditor();
    this.selectedMember = '';
    this.rows = [];
    this.machines = [];
    this.members = {};
    this.assigned = {};
  }

  disconnectedCallback(): void {
    window.removeEventListener('focus', this.refreshTarget);
    this.clear();
    super.disconnectedCallback();
  }

  private validAssignment(a: Assignment): boolean {
    return (
      !!a &&
      this.matchesTarget(a) &&
      ['owner', 'member', 'service', 'personal', 'unassigned'].includes(
        a.mode
      ) &&
      (this.kind === 'key' || a.mode !== 'personal')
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

  /** Recheck a changed directory status without flashing it over a confirmed row. */
  async refreshMembers(
    inventory: MCPServer[],
    changes: MemberStatus[],
    signal: AbortSignal
  ): Promise<boolean> {
    if (
      !this.reconcileMembers ||
      inventory !== this.inventory ||
      this.interactionActive ||
      this.loading ||
      !changes.every(({ server_id }) =>
        this.rows.some((row) => row.server_id === server_id)
      )
    )
      return false;
    await this.load(signal);
    return true;
  }

  private matchesTarget(binding: Assignment): boolean {
    if (
      (binding.kind && binding.kind !== this.kind) ||
      (binding.principal_id && binding.principal_id !== this.principalId)
    )
      return false;
    return this.kind === 'agent'
      ? !binding.api_key_id &&
          (!binding.agent_id || binding.agent_id === this.principalId)
      : !binding.agent_id &&
          (!binding.api_key_id || binding.api_key_id === this.principalId);
  }

  private async load(poll?: AbortSignal): Promise<void> {
    const generation = this.generation;
    const read = ++this.read;
    const inventory = this.inventory;
    const selfList =
      !!this.reconcileMembers && !this.principalId && !this.serverId;
    const reader = selfList ? getConsoleReaderIdentity() : null;
    const signal = poll
      ? AbortSignal.any([poll, this.lifetime.signal])
      : this.lifetime.signal;
    const current = () =>
      generation === this.generation &&
      read === this.read &&
      !signal.aborted &&
      (!poll || !this.interactionActive) &&
      (!(poll || selfList) || this.current(generation)) &&
      (!selfList || reader === getConsoleReaderIdentity());
    const previous = this.rows.map((r) => r.server_id);
    if (!poll) this.loading = true;
    try {
      if (poll) {
        await verifySignInViewer(signal);
        if (!current()) return;
        if (!(await this.bindingCurrent(signal)))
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
        inventory?.filter(
          (s) => personalServer(s) && knownState(s.member_connection_state)
        );
      const rows = all.filter(
        (r) =>
          !!r.server_id &&
          (!eligible ||
            eligible.some((s) =>
              selfList ? matchesService(s, r) : s.id === r.server_id
            )) &&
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
      let machines: Assignment[] = [];
      if (
        !rosterUnavailable &&
        this.serverId &&
        !this.principalId &&
        rows.some((r) => r.can_administer)
      ) {
        try {
          machines = await request<Assignment[]>(
            '/' + this.serverId + '/machines',
            'GET',
            undefined,
            signal,
            current
          );
          if (!Array.isArray(machines)) machines = [];
        } catch {
          rosterUnavailable = true;
        }
        if (!current()) return;
      }
      if (selfList && inventory !== this.inventory) return;
      const params = new URLSearchParams(location.search);
      const target = this.principalId
        ? this.focusServer || params.get('assign')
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
      this.machines = machines;
      this.loading = false;
      this.members = members;
      this.assigned = assigned;
      this.reportRead();
      if (poll) {
        this.reportPoll(previous);
        return;
      }
      if (inventory && selfList && !this.busy && rows.length)
        this.publishStates([], inventory);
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
      if (current() && (!selfList || inventory === this.inventory)) {
        this.rows = [];
        this.machines = [];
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
      this.publishStates(previous, this.inventory);
  }

  private publishStates(previous: string[], inventory?: MCPServer[]): void {
    // A removed row or refused refresh cannot leave a previous grant
    // on the card. Only invalidate servers this panel represented.
    const states = new Map(this.rows.map((row) => [row.server_id, row]));
    const reconcile = inventory && this.reconcileMembers;
    const ids = reconcile
      ? [...new Set([...previous, ...states.keys()])]
      : previous;
    const detail = ids.map((server_id) => ({
      server_id,
      state: states.get(server_id)?.state ?? null,
      sign_in_error: states.get(server_id)?.sign_in_error ?? null,
    }));
    if (reconcile && inventory) {
      if (detail.length) {
        const updated = reconcile(inventory, detail);
        if (updated !== inventory) this.reflectedInventory = updated;
      }
      return;
    }
    this.dispatchEvent(
      new CustomEvent('member-connections-changed', {
        bubbles: true,
        composed: true,
        detail,
      })
    );
  }

  private async act(work: () => Promise<unknown>): Promise<void> {
    if (
      this.busy ||
      this.reviewBlocked ||
      !this.isConnected ||
      !this.current(this.generation)
    )
      return;
    ++this.read;
    const previous = this.summary
      ? [this.summary.id]
      : this.rows.map((row) => row.server_id);
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const result = await work();
      if (!this.current(generation) || result === 'redirect') return;
      this.closeEditor();
      if (this.personal) {
        this.dispatchEvent(new CustomEvent('personal-connection-changed'));
        return;
      }
      this.rows = [];
      this.machines = [];
      this.members = {};
      this.assigned = {};
      if (this.principalId)
        showToast('Connection settings updated.', 'success');
      await this.load();
      if (generation !== this.generation) return;
      if (this.principalId) {
        this.dispatchEvent(new Event('assignment-changed'));
      } else {
        this.publishStates(previous);
      }
    } catch (error) {
      if (this.current(generation)) {
        if (error instanceof ConnectionReviewUnavailable) {
          if (this.editing) this.reviewBlocked = true;
          else this.clearRows();
          this.error =
            'The assignment changed or review is unavailable. Refresh and check the connection in the updated console before saving again.';
          return;
        }
        if (this.principalId) this.clearRows();
        else this.closeEditor();
        this.error =
          error instanceof SignInInterrupted
            ? 'The assignment was saved, but sign-in could not start. Refresh and check the assignment. If it is still disconnected, choose Sign in without replacing it.'
            : this.principalId
              ? 'Could not verify the connection. Refresh and check the current assignment before making another change.'
              : 'Connection settings could not be saved or loaded. Refresh to check the current status.';
      }
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  /** A key link must still resolve to the caller the person inspected. */
  private async bindingCurrent(signal: AbortSignal): Promise<boolean> {
    if (!this.checkBinding) return !this.sourceKey;
    return (await this.checkBinding(signal)) === true;
  }

  /** Recheck the chosen provider and assignee before replacing a delegation.
   * Reassignment resets consent, even for the same member. */
  private async unchanged(
    row: SignInTarget,
    memberId: string
  ): Promise<boolean> {
    const signal = this.lifetime.signal;
    await verifySignInViewer(signal);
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
      this.bindingCurrent(signal),
    ]);
    const provider = services.find((s) => s.server_id === row.server_id);
    const member = (rows: Member[], id: string) =>
      rows.find((m) => m.user_id === id);
    const sameMember = (id: string): boolean => {
      const current = member(roster, id);
      const old = member(this.members[row.server_id], id);
      return (
        !!current &&
        memberName(current) === memberName(old) &&
        current.state === old?.state
      );
    };
    return (
      !signal.aborted &&
      bound &&
      owner === this.currentOwner &&
      provider?.can_administer === true &&
      provider.name === row.name &&
      provider.auth_type === row.auth_type &&
      provider.agent_key_header === row.agent_key_header &&
      provider.grant_revision === row.grant_revision &&
      assignment.credential_kind === before.credential_kind &&
      this.validAssignment(assignment) &&
      assignment.mode === before.mode &&
      assignment.id === before.id &&
      assignment.user_id === before.user_id &&
      assignment.consented_at === before.consented_at &&
      (!memberId || sameMember(memberId)) &&
      assignment.state === before.state &&
      assignment.authorization_id === before.authorization_id &&
      assignment.provider_identity === before.provider_identity &&
      signInError(assignment.state, assignment.sign_in_error) ===
        before.sign_in_error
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
    if (!(await this.bindingCurrent(signal))) return false;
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
    if (
      fresh.can_administer !== true ||
      row.grant_revision !== fresh.grant_revision ||
      row.agent_key_header !== fresh.agent_key_header
    )
      return false;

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
      !!expected?.id &&
      assignment.credential_kind === expected.credential_kind &&
      (assignment.credential_kind === 'oauth' ||
        (assignment.credential_kind === undefined &&
          !row.grant_revision &&
          !row.agent_key_header)) &&
      assignment.id === expected.id &&
      assignment.agent_id === expected.agent_id &&
      assignment.api_key_id === expected.api_key_id &&
      assignment.state === expected.state &&
      signInError(assignment.state, assignment.sign_in_error) ===
        (expected.sign_in_error ?? null)
    );
  }

  private openSignIn(url: string): void {
    location.assign(url);
  }

  private async oauth(
    row: SignInTarget,
    scope: string,
    expected?: Assignment,
    draftCurrent?: () => boolean
  ): Promise<'redirect'> {
    const generation = this.generation;
    const current = () =>
      this.current(generation) &&
      (!draftCurrent || draftCurrent()) &&
      (!this.principalId || this.rows.includes(row as Connection)) &&
      scope === (this.principalId ? this.path(row) : '/' + row.server_id);
    try {
      if (
        !current() ||
        !(await this.checkRetry(row, current, expected)) ||
        !current()
      )
        throw new Error('Connection changed.');
      const { authorize_token } = await request<{ authorize_token: string }>(
        scope + (expected ? '/reviewed/authorize-token' : '/authorize-token'),
        'POST',
        expected ? reviewedAssignment(row, expected) : undefined,
        this.lifetime.signal,
        current
      );
      if (
        !current() ||
        typeof authorize_token !== 'string' ||
        !authorize_token ||
        !(await this.checkRetry(row, current, expected)) ||
        !current()
      )
        throw new Error('Connection changed.');
      this.openSignIn(
        REST_API_PREFIX +
          '/mcp-servers/' +
          row.server_id +
          '/oauth/authorize?code=' +
          encodeURIComponent(authorize_token)
      );
      return 'redirect';
    } catch (error) {
      if (this.current(generation)) {
        this.clearRows();
        if (this.principalId && draftCurrent) throw new SignInInterrupted();
        if (!this.principalId && !this.personal)
          this.publishStates([row.server_id]);
      }
      throw error;
    }
  }

  private save(row: SignInTarget, form: HTMLFormElement): Promise<void> {
    if (
      this.reviewBlocked ||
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
      const member = mode === 'member' ? this.selectedMember : '';
      const methods = mode === 'service' && row.auth_type === 'oauth';
      if (
        !original ||
        !['member', 'service'].includes(mode) ||
        (mode === 'member' && (!member || member !== data.get('user_id'))) ||
        (methods && data.get('method') !== method) ||
        (mode === 'service' &&
          !signIn &&
          (typeof token !== 'string' ||
            !token.trim() ||
            (methods &&
              (!this.supportsKeys(row) ||
                token !== token.trim() ||
                /[^ -~]/.test(token))))) ||
        ((mode !== 'service' || signIn) && token !== null)
      ) {
        this.error =
          'Check the connection method and enter a valid credential.';
        return Promise.resolve();
      }
      const current = () =>
        this.current(generation) &&
        this.editing === row.server_id &&
        this.choice === mode &&
        this.credentialKind === method &&
        this.assigned[row.server_id] === original &&
        path === this.path(row) &&
        form.isConnected &&
        (!methods ||
          form.querySelector<HTMLInputElement>('input[name="method"]:checked')
            ?.value === method) &&
        (mode !== 'member' ||
          (this.selectedMember === member &&
            form.querySelector('select')?.value === member));
      return this.act(async () => {
        if (!(await this.unchanged(row, member)) || !current())
          throw Error('Assignment changed');
        const id = await request<string | null>(
          path + '/reviewed',
          'PUT',
          {
            mode,
            ...reviewedAssignment(row, original),
            user_id: member || null,
            token,
          },
          this.lifetime.signal,
          current
        );
        if (!current()) throw new Error('Assignment changed.');
        if (!id || id === original.id)
          throw new Error('Check the saved assignment.');
        if (methods) {
          if (signIn) {
            return this.oauth(
              row,
              path,
              {
                ...original,
                mode,
                id,
                credential_kind: 'oauth',
                state: 'disconnected',
                sign_in_error: null,
              },
              current
            );
          } else {
            const saved = await request<Assignment>(
              path,
              'GET',
              undefined,
              this.lifetime.signal,
              current
            );
            if (
              !current() ||
              !this.validAssignment(saved) ||
              !!saved.authorization_id ||
              !!saved.user_id ||
              !!saved.provider_identity ||
              saved.id !== id ||
              saved.mode !== 'service' ||
              saved.credential_kind !== 'key' ||
              saved.state !== 'connected'
            )
              throw new Error('Check the saved assignment.');
          }
        }
      });
    }
    return this.act(() =>
      request(
        '/' + row.server_id + '/token',
        'PUT',
        { token },
        this.lifetime.signal
      )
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
        methods
          ? html`<fieldset
              class="methods"
              aria-label="Connection method"
              ?disabled=${this.busy || this.reviewBlocked}
            >
              <label
                ><input
                  type="radio"
                  name="method"
                  value="oauth"
                  .checked=${signIn}
                  @change=${() => changeMethod('oauth')}
                />Sign in with a dedicated account</label
              >
              <label
                ><input
                  type="radio"
                  name="method"
                  value="key"
                  ?disabled=${!supportsKeys}
                  .checked=${!signIn}
                  @change=${() => changeMethod('key')}
                />Use an API key</label
              >
              ${supportsKeys && !signIn ? html`<small>Only this caller will use the key. ${row.agent_key_header === 'Authorization' ? 'Sent as a Bearer token in Authorization.' : `Sent as entered in ${row.agent_key_header}.`}</small>` : nothing}
              ${!supportsKeys ? html`<small>Update the server before assigning a dedicated key.</small>` : nothing}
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
                    ? 'Starting sign-in replaces the current assignment even if you cancel at the provider. Use a dedicated account and check the returned identity before confirming.'
                    : 'Use a restricted credential issued for this caller.'
              }</small
            >`
          : nothing
      }
      ${
        this.principalId && this.choice === 'member'
          ? html`<label
              >Member<select
                name="user_id"
                required
                ?disabled=${this.busy || this.reviewBlocked}
                @change=${(e: Event) => (this.selectedMember = (e.target as HTMLSelectElement).value)}
              >
                <option value="" ?selected=${!this.selectedMember}>
                  Choose a member
                </option>
                ${this.members[row.server_id]?.map((m) => html`<option value=${m.user_id} ?selected=${this.selectedMember === m.user_id}>${memberName(m) || 'Member'}</option>`)}
              </select></label
            >`
          : nothing
      }
      ${(!this.principalId || this.choice === 'service') && !signIn && (!methods || supportsKeys) ? html`<label> ${row.auth_type === 'basic' ? 'Username and password, as user:password' : row.auth_type !== 'bearer' ? 'Restricted API key' : 'Provider token'}<input type="password" name="token" autocomplete="off" required ?disabled=${this.reviewBlocked} /></label>` : nothing}
      <div class="buttons">
        <sl-button
          size="small"
          type="submit"
          variant="primary"
          ?disabled=${this.reviewBlocked || (this.choice === 'member' && !this.selectedMember) || (methods && !signIn && !supportsKeys)}
          ?loading=${this.busy}
          >${signIn ? 'Sign in' : this.choice === 'member' ? 'Request consent' : 'Save'}</sl-button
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
    if (this.reviewBlocked) this.clearRows();
    else this.closeEditor();
    await this.updateComplete;
    this.renderRoot
      .querySelector<HTMLElement>(
        `[data-server="${CSS.escape(row.server_id)}"] sl-button`
      )
      ?.focus();
  }

  private badge(state: string, key = false): TemplateResult {
    if (key && state === 'reconnect_required')
      return html`<sl-badge class="chip" pill variant="warning"
        >Needs replacement</sl-badge
      >`;
    const label = states[state] || states.unavailable;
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

  private async changeAssignment(
    row: Connection,
    a: Assignment,
    confirm: boolean
  ): Promise<void> {
    const generation = this.generation;
    const path = this.path(row);
    const current = () =>
      this.current(generation) &&
      this.assigned[row.server_id] === a &&
      path === this.path(row) &&
      this.rows.includes(row);
    if (!current()) return;
    const accepted = await confirmDialog(
      confirm
        ? {
            title: 'Confirm dedicated account',
            message:
              row.name + ' · ' + (a.provider_identity || 'Identity unverified'),
            detail:
              'Confirm that this is a dedicated account. Anyone who can run this caller can use its provider permissions.',
            confirmLabel: 'Confirm account',
          }
        : {
            title: 'Disconnect from ' + row.name + '?',
            message:
              'This caller will lose access. Its own credential will be removed from Preloop. Member sign-ins are kept.',
            detail: 'Revoke reusable credentials at the provider too.',
            variant: 'danger',
            confirmLabel: 'Disconnect',
          }
    );
    if (!accepted || !current()) return;
    await this.act(async () => {
      if (!(await this.unchanged(row, ''))) throw Error('Assignment changed');
      if (!current()) return;
      if (confirm)
        await request(
          path + '/confirm',
          'POST',
          { authorization_id: a.authorization_id },
          this.lifetime.signal,
          current
        );
      else
        await request(
          path + '/reviewed',
          'PUT',
          {
            mode: 'unassigned',
            ...reviewedAssignment(row, a),
          },
          this.lifetime.signal,
          current
        );
    });
  }

  private machine(
    row: Connection,
    a: Assignment,
    roster = false
  ): TemplateResult {
    const member =
      memberName(
        this.members[row.server_id]?.find((m) => m.user_id === a.user_id)
      ) || 'Member';
    const own = a.mode === 'service';
    const assignee = this.members[row.server_id]?.find(
      (m) => m.user_id === a.user_id
    );
    const changedOwner =
      !roster &&
      a.mode === 'owner' &&
      this.currentOwner !== undefined &&
      this.currentOwner !== a.user_id;
    const key = own && row.auth_type === 'oauth' && a.credential_kind === 'key';
    const personal = a.mode === 'personal';
    const empty = a.mode === 'unassigned';
    const inconsistent =
      (empty && !!a.id) ||
      (!empty && !personal && !a.id) ||
      !['owner', 'member', 'service', 'personal', 'unassigned'].includes(
        a.mode
      ) ||
      !['oauth', 'api_key', 'bearer', 'basic'].includes(row.auth_type) ||
      (!own && a.credential_kind != null) ||
      (own &&
        ((a.credential_kind === undefined &&
          (!!row.grant_revision || !!row.agent_key_header)) ||
          (a.credential_kind !== undefined &&
            (row.auth_type === 'oauth'
              ? a.credential_kind !== 'oauth' && !key
              : a.credential_kind !== 'key')) ||
          (key &&
            (!row.agent_key_header ||
              !row.grant_revision ||
              !!a.authorization_id ||
              !['connected', 'reconnect_required'].includes(a.state))) ||
          (a.state === 'confirmation_required' &&
            (!a.authorization_id || row.auth_type !== 'oauth'))));
    const state = this.reviewBlocked
      ? 'unavailable'
      : changedOwner
        ? 'assignment_required'
        : !inconsistent &&
            a.state &&
            Object.prototype.hasOwnProperty.call(states, a.state)
          ? a.state
          : 'unavailable';
    const pending =
      own &&
      !key &&
      row.auth_type === 'oauth' &&
      state === 'confirmation_required' &&
      !!a.id &&
      !!a.authorization_id;
    const refused =
      state === 'member_unavailable' || state === 'assignment_required';
    const label = inconsistent
      ? 'Connection method unavailable'
      : personal
        ? 'Signed-in member’s own connection'
        : own
          ? row.auth_type === 'oauth' && a.credential_kind
            ? key
              ? 'Own connection · API key'
              : 'Own connection · Dedicated account'
            : 'Dedicated service connection'
          : a.mode === 'owner'
            ? 'Owner connection · Legacy owner · no recorded consent'
            : a.mode === 'member'
              ? 'Assigned member · ' +
                member +
                (assignee && (!a.state || a.state === 'consent_required')
                  ? (a.consented_at
                      ? ' · consent recorded · '
                      : ' · awaiting consent · ') +
                    memberConnection(assignee.state).label
                  : '')
              : roster
                ? 'Unassigned'
                : 'No connection assigned to this ' + this.kind;
    const retry =
      own &&
      !key &&
      !!a.id &&
      row.auth_type === 'oauth' &&
      (state === 'reconnect_required' ||
        state === 'connecting' ||
        state === 'disconnected')
        ? memberConnection(state, a.sign_in_error)
        : null;
    const reason = this.reviewBlocked
      ? ''
      : changedOwner
        ? 'Owner changed. Review the assignment.'
        : state === 'consent_required'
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
                    ? a.sign_in_error === 'expired' && retry
                      ? retry.label +
                        '. ' +
                        row.name +
                        ' did not send you back within 10 minutes. If it showed an error, choose Register again on the server.'
                      : a.sign_in_error === 'refresh_invalid_client'
                        ? row.name +
                          ' no longer recognises Preloop’s registration.'
                        : a.sign_in_error && retry?.action === 'Retry'
                          ? retry.label
                          : 'The credential expired or was rejected.'
                    : '';
    const edit = (choice: string): void => {
      ++this.read;
      this.closeEditor();
      this.editing = row.server_id;
      this.choice = choice;
      this.credentialKind = key ? 'key' : 'oauth';
      this.selectedMember =
        choice === 'member' &&
        a.mode === 'member' &&
        this.members[row.server_id]?.some((m) => m.user_id === a.user_id)
          ? a.user_id!
          : '';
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
          <small role="status">${label}</small
          >${reason ? html`<small>${reason}</small>` : nothing}
        </div>
        ${this.badge(empty && !inconsistent && !roster && !this.reviewBlocked ? 'unassigned' : state, key)}
        ${this.lastUse(a.last_used_at)}
        ${
          roster ||
          this.reviewBlocked ||
          personal ||
          inconsistent ||
          (!empty && state === 'unavailable')
            ? nothing
            : html`<div class="actions">
                ${pending ? html`<sl-button size="small" variant="primary" ?disabled=${this.busy} @click=${() => this.changeAssignment(row, a, true)}>Confirm account</sl-button>` : nothing}
                <sl-button
                  size="small"
                  ?data-service-sign-in=${!!retry}
                  variant=${empty ? 'primary' : 'default'}
                  ?disabled=${this.busy}
                  @click=${() => (retry ? this.act(() => this.oauth(row, this.path(row), a)) : edit('service'))}
                  >${retry?.action ?? (own ? (state === 'connected' || pending || key ? 'Replace' : 'Reconnect') : 'Use own connection')}</sl-button
                >
                ${retry ? html`<sl-button size="small" ?disabled=${this.busy} @click=${() => edit('service')}>Replace</sl-button>` : nothing}
                ${html`<sl-button
                  size="small"
                  ?disabled=${this.busy}
                  @click=${() => edit('member')}
                  >${refused ? 'Review access' : !own && !empty ? 'Replace' : 'Assign member'}</sl-button
                >`}
                ${empty ? nothing : html`<sl-button size="small" variant="text" ?disabled=${this.busy} @click=${() => this.changeAssignment(row, a, false)}>Disconnect</sl-button>`}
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
        ++this.read;
        this.editing = row.server_id;
      }}
      >${memberConnection(row.state, row.sign_in_error).action}</sl-button
    >`;
  }

  /** Shown where the button is, so it is read before leaving the console. */
  private guidance(row: SignInTarget, administrator = false): unknown {
    const text =
      row.auth_type === 'oauth'
        ? signInGuidance(row.name, row.state, row.sign_in_error, administrator)
        : '';
    return text ? html`<small class="guidance">${text}</small>` : nothing;
  }

  private async registerAgain(row: Connection): Promise<void> {
    const generation = this.generation;
    const current = (): boolean =>
      this.current(generation) && this.rows.includes(row) && !this.busy;
    const result = await registerClientAgain(
      { id: row.server_id, name: row.name },
      current
    );
    if (result && this.current(generation))
      showToast(result.message, result.ok ? 'success' : 'warning');
  }

  /** Nobody else learns of these: the provider never told Preloop. */
  private stuckMembers(row: Connection): unknown {
    if (!row.can_administer || row.auth_type !== 'oauth') return nothing;
    const stuck = this.members[row.server_id]?.filter(
      (m) => m.state !== 'connected' && (m.expired_attempts ?? 0) >= 2
    );
    return html`${stuck?.map(
        (m) =>
          html`<p role="status" class="stuck">
            ${memberName(m) || 'Member'} started sign-in to ${row.name}
            ${m.expired_attempts} times in a row and was never sent back. Check
            that they have an account there with access to your organization. If
            ${row.name} shows an error page, register again.
          </p>`
      )}<sl-button
        size="small"
        data-register-client
        ?disabled=${this.busy}
        @click=${() => this.registerAgain(row)}
        >Register again</sl-button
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
      ${!member.connected ? html`${this.action(row)}${this.guidance(row)}` : nothing}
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
    if (this.principalId) {
      const assignment = this.assigned[row.server_id];
      const valid = this.validAssignment(assignment);
      if (!valid)
        return html`<p role="alert">Provider assignment unavailable.</p>`;
      const assignee = this.members[row.server_id]?.find(
        (member) => member.user_id === assignment.user_id
      );
      const reviewAgent =
        this.sourceKey &&
        this.kind === 'agent' &&
        this.focusServer === row.server_id &&
        this.reviewedAssignment !== assignment?.id;
      if (
        reviewAgent &&
        assignment.mode === 'service' &&
        assignment.id &&
        (knownState(assignment.state) ||
          assignment.state === 'confirmation_required')
      )
        return html`<div class="row" tabindex="-1" data-server=${row.server_id}>
          <strong>${row.name}</strong>
          <sl-button
            size="small"
            ?disabled=${this.busy}
            @click=${async () => {
              this.reviewedAssignment = assignment.id;
              await this.updateComplete;
              this.renderRoot
                .querySelector<HTMLElement>(
                  '[data-service-sign-in], .actions sl-button'
                )
                ?.focus();
            }}
            >Review agent sign-in</sl-button
          >
        </div>`;
      return html`${this.machine(row, assignment)}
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
      } `;
    }
    return html`<div class="row" tabindex="-1" data-server=${row.server_id}>
        <div class="title">
          <strong>${row.name}</strong>
          <small
            >${memberConnection(row.state, row.sign_in_error).label}${row.state === 'connected' && row.provider_identity ? ' as ' + row.provider_identity : ''}</small
          >
          ${this.guidance(row, row.can_administer)}
        </div>
        ${knownState(row.state) ? this.action(row) : nothing}
        ${knownState(row.state) && row.state !== 'disconnected' ? html`<sl-button size="small" @click=${() => this.act(() => request('/' + row.server_id, 'DELETE'))}>Disconnect</sl-button>` : nothing}
      </div>
      ${disclose(this.editing === row.server_id, () => this.editor(row))}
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
              ${this.stuckMembers(row)}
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
                        <td>${memberName(m) || 'Member'}</td>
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
      ${this.principalId && this.focusServer && this.assigned[this.focusServer]?.principal_name ? html`<p>${this.assigned[this.focusServer].principal_name}</p>` : nothing}
      ${this.rows.map((row) => this.row(row))}
      ${
        this.error
          ? html`<p role="alert">${this.error}</p>
              <button
                type="button"
                ?disabled=${this.busy || this.loading}
                @click=${() => {
                  if (this.reviewBlocked) this.clearRows();
                  void this.load();
                }}
              >
                Refresh
              </button>`
          : nothing
      }
    </section>`;
  }
}
