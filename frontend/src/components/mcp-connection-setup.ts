import { selectArrowStyles } from '../styles/page-frame';
import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  hasConsoleIdentity,
  listConnectedMcpClients,
  type ConnectedMcpClient,
  type UserProfile,
} from '../api';
import { canManageServer, hasPermission } from '../permissions';
import {
  assignmentBlocker,
  toolSetRequest,
  ToolSetRequestError,
  type MemberAccess,
  type ToolSet,
} from '../services/tool-sets';
import { auditHref } from '../utils/audit-link';
import { type McpMode, mcpModeSelector, mcpEndpoint } from './mcp-discovery';
import { MCP_SETUP_CLIENTS, mcpSignInSetup } from '../utils/ide-configs';
import type { ToolWithRules } from './tools-editor-component';
import {
  incompleteSignIn,
  memberConnection,
  personalServer,
  knownState,
} from '../utils/mcp-sign-in';
import type { MCPServer } from './mcp-server-card';
import './preloop-deploy-wizard';
import './upstream-connections';

type MemberConnection = ReturnType<typeof memberConnection>;

interface SetupRefresh {
  user: UserProfile;
  discoveryId?: string;
  verification?: {
    scope: string;
    clients: ConnectedMcpClient[];
    heights: Record<'guide' | 'scope' | 'client', number>;
  };
}

/** Match the selected upstream route, including the saved set's restrictions. */
export function includesSetupTool(set: ToolSet, tool: ToolWithRules): boolean {
  const name = tool.upstream_name ?? tool.name;
  return !!(
    set.enabled &&
    tool.source === 'mcp' &&
    (!set.read_only || tool.read_only_hint === true || tool.code_inspection) &&
    set.members.some(
      (member) =>
        member.mcp_server_id === tool.source_id &&
        (member.tool_name === null || member.tool_name === name)
    ) &&
    !set.rules?.some(
      (rule) =>
        rule.mcp_server_id === tool.source_id &&
        rule.tool_name === name &&
        rule.decision === 'deny'
    )
  );
}

@customElement('mcp-connection-setup')
export class McpConnectionSetup extends LitElement {
  @property({ attribute: false }) user: UserProfile | null = null;
  @property({ attribute: false }) servers: MCPServer[] = [];
  @property({ attribute: false }) tools: ToolWithRules[] = [];
  /** Null means the host could not verify the current membership. */
  @property({ attribute: false }) memberAccess?: MemberAccess | null;
  /** The routed setup page also checks the current console session. */
  @property({ attribute: false }) discoveryActions?: {
    signIn: boolean;
    edit: boolean;
    scan: boolean;
  };
  @property({ attribute: false }) canRegister = false;
  @state() private mcpMode: McpMode = 'native';
  @state() private managed = false;
  @property({ type: Boolean }) inventoryReady = false;
  @property({ type: Boolean }) setupBlocked = false;
  @property({ type: Boolean }) loading = false;
  @property() assignedSlug = '';
  @property({ attribute: false }) assignments: MemberAccess['assignments'] = [];
  @property() toolSetsHref = '';
  @property() assignmentBlocker = '';
  @property() serverId = '';
  @state() private sets: ToolSet[] | null = null;
  @state() private setStatus: 'loading' | 'ready' | 'denied' | 'error' =
    'loading';
  @state() private personalServerId = '';
  @state() private slug = '';
  private selectionId = '';
  @state() private client: keyof typeof MCP_SETUP_CLIENTS | 'other' = 'other';
  @state() private clients: ConnectedMcpClient[] | null = null;
  @state() private clientError = false;
  @state() private checking = false;
  private generation = 0;
  private pending?: SetupRefresh;
  private heldButton: EventTarget | null = null;

  static styles = css`
    :host {
      display: block;
      border: 1px solid var(--console-hairline);
      border-radius: var(--sl-border-radius-medium);
      padding: var(--sl-spacing-medium);
      font-size: var(--console-text-body, 0.875rem);
    }
    header,
    .actions,
    .copy {
      display: flex;
      gap: var(--sl-spacing-small);
      align-items: center;
      flex-wrap: wrap;
    }
    header {
      justify-content: space-between;
    }
    h2,
    h3,
    p {
      margin-block: 0 var(--sl-spacing-small);
    }
    h2 {
      font-size: 1.125rem;
    }
    h3 {
      font-size: 1rem;
    }
    ol {
      display: flow-root;
      margin-block: 0;
      padding-inline-start: var(--sl-spacing-large);
    }
    li {
      box-sizing: border-box;
      border-block-start: 1px solid var(--console-hairline);
      padding-block: var(--sl-spacing-medium);
    }
    li:last-child {
      padding-block-end: 0;
    }
    label {
      display: block;
      margin-block: var(--sl-spacing-small);
    }
    select {
      display: block;
      max-width: 100%;
      padding: var(--sl-spacing-x-small);
      margin-top: var(--sl-spacing-2x-small);
      color: inherit;
      background: var(--sl-input-background-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-input-border-radius-medium);
      font: inherit;
      ${selectArrowStyles}
    }
    pre {
      min-width: 0;
      flex: 1 1 16rem;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      margin: 0;
    }
    .copy {
      background: var(--console-page);
      padding: var(--sl-spacing-x-small);
      margin-block: var(--sl-spacing-small);
    }
    sl-switch {
      display: block;
      margin-block: var(--sl-spacing-medium);
    }
    a {
      color: var(--sl-color-primary-700);
    }
    .limits {
      overflow-wrap: anywhere;
    }
    :host([data-console-setup]) :is(select, a) {
      min-height: var(--target);
    }
    :host([data-console-setup]) a {
      display: inline-flex;
      align-items: center;
    }
    dt {
      font-weight: 600;
    }
    dd {
      margin-inline-start: 0;
      margin-block-end: var(--sl-spacing-x-small);
    }
  `;

  protected willUpdate(changed: Map<PropertyKey, unknown>): void {
    const pending = this.pending;
    if (
      changed.has('user') &&
      (!pending ||
        pending.user.id !== this.user?.id ||
        pending.user.account_id !== this.user?.account_id ||
        pending.user.enroll_only !== this.user?.enroll_only)
    ) {
      // Retire the previous membership's sets before rendering the new one.
      this.pending = undefined;
      void this.refreshAccess();
    }
    const oldServers = changed.get('servers') as MCPServer[] | undefined;
    const statusOnly =
      oldServers &&
      oldServers.length === this.servers.length &&
      oldServers.every(
        (row, i) =>
          row.id === this.servers[i].id &&
          row.auth_type === this.servers[i].auth_type &&
          row.status === this.servers[i].status &&
          row.connection_mode === this.servers[i].connection_mode &&
          row.is_shared === this.servers[i].is_shared
      );
    if (
      [
        'user',
        'serverId',
        'assignedSlug',
        'memberAccess',
        'canRegister',
        'slug',
        'tools',
        ...(statusOnly ? [] : ['servers']),
        'sets',
        'loading',
        'inventoryReady',
        'setupBlocked',
      ].some((key) => changed.has(key))
    ) {
      this.mcpMode = 'native';
      this.managed = false;
      const previous = changed.get('user') as UserProfile | null;
      if (
        previous &&
        (previous.id !== this.user?.id ||
          previous.account_id !== this.user?.account_id)
      ) {
        this.slug = this.selectionId = '';
      }
    }
    if (
      changed.has('user') ||
      !this.signedIn ||
      this.personalServerId !== this.serverId ||
      !this.inventoryReady ||
      !this.servers.some(
        (s) =>
          s.id === this.personalServerId &&
          personalServer(s) &&
          memberConnection(s.member_connection_state).action
      )
    ) {
      if (this.personalServerId) this.send('setup-personal-finished');
      this.personalServerId = '';
    }
    if (changed.has('serverId')) {
      this.slug = this.selectionId = '';
      this.personalServerId = '';
    }
    if (
      changed.has('serverId') ||
      changed.has('user') ||
      changed.has('memberAccess') ||
      changed.has('assignedSlug') ||
      changed.has('slug') ||
      (changed.has('inventoryReady') && !this.inventoryReady) ||
      (changed.has('setupBlocked') && this.setupBlocked) ||
      (changed.has('loading') && this.loading)
    ) {
      this.clearVerification();
    }
    if (this.pending) {
      if (changed.has('serverId') || changed.has('slug')) {
        this.pending.verification = undefined;
        this.pending.discoveryId = undefined;
      }
      if (!this.loading && this.setStatus !== 'loading') {
        const { verification } = this.pending;
        this.pending = undefined;
        if (verification && verification.scope === this.verificationScope())
          this.clients = verification.clients;
      }
    }
  }

  private clearVerification(): void {
    this.clientRevision++;
    this.checking = false;
    this.clients = null;
    this.clientError = false;
  }

  disconnectedCallback(): void {
    this.generation++;
    this.pending = undefined;
    this.heldButton = null;
    this.clearVerification();
    this.mcpMode = 'native';
    this.managed = false;
    super.disconnectedCallback();
  }

  private get signedIn(): boolean {
    return (
      !!this.user?.id?.trim() &&
      !!this.user.account_id?.trim() &&
      !this.user.enroll_only
    );
  }

  private get refreshing(): boolean {
    return this.loading || !!this.pending;
  }

  focusHeading(): void {
    this.renderRoot.querySelector<HTMLElement>('h2')?.focus();
  }

  private send(action: string, detail?: string): void {
    this.dispatchEvent(new CustomEvent(action, { detail }));
  }

  private can(permission: string): boolean {
    return !!this.user && hasPermission(this.user.permissions, permission);
  }

  private async refreshAccess(request?: Promise<ToolSet[]>): Promise<void> {
    const generation = ++this.generation;
    this.sets = null;
    this.setStatus = 'loading';
    if (!this.signedIn) return;
    await (request ?? toolSetRequest<ToolSet[]>())
      .then((sets) => {
        if (generation !== this.generation) return;
        if (!Array.isArray(sets)) {
          this.setStatus = 'error';
          return;
        }
        this.sets = sets;
        this.setStatus = 'ready';
        if (!request && this.isConnected)
          this.dispatchEvent(new CustomEvent('setup-sets', { detail: sets }));
      })
      .catch((error: unknown) => {
        if (generation !== this.generation) return;
        this.setStatus =
          error instanceof ToolSetRequestError && error.status === 403
            ? 'denied'
            : 'error';
      });
  }

  private clientRevision = 0;

  private get checkingBlocked(): boolean {
    return (
      !this.signedIn ||
      this.refreshing ||
      !this.inventoryReady ||
      this.memberAccess === null ||
      !!this.assignmentBlocker ||
      this.setupBlocked ||
      this.setStatus === 'error' ||
      (this.setStatus === 'denied' && !!this.memberAccess?.can_manage)
    );
  }

  private async checkClient(): Promise<void> {
    if (
      this.checking ||
      !this.user ||
      this.checkingBlocked ||
      !this.isConnected
    )
      return;
    const revision = ++this.clientRevision;
    const userId = this.user.id;
    const current = (): boolean =>
      this.isConnected &&
      !this.checkingBlocked &&
      revision === this.clientRevision;
    this.checking = true;
    this.clientError = false;
    try {
      const clients = await listConnectedMcpClients();
      if (current())
        this.clients = clients.filter((row) => row.user_id === userId);
    } catch {
      if (current()) {
        this.clients = null;
        this.clientError = true;
      }
    } finally {
      if (revision === this.clientRevision) this.checking = false;
    }
  }

  private availableTools(serverId: string): ToolWithRules[] {
    return this.tools.filter(
      (tool) =>
        tool.source === 'mcp' &&
        tool.source_id === serverId &&
        tool.is_enabled &&
        tool.is_supported !== false &&
        !tool.missing_tool &&
        !tool.shadowed
    );
  }

  private scopedSets(serverId: string, tools: ToolWithRules[]): ToolSet[] {
    return (this.sets ?? []).filter(
      (set) =>
        set.enabled &&
        !set.include_builtins &&
        set.members.every(
          (member) =>
            member.mcp_server_id === serverId && member.tool_name !== null
        ) &&
        tools.some((tool) => includesSetupTool(set, tool))
    );
  }

  private renderService(
    server: MCPServer | undefined,
    member: MemberConnection | undefined
  ) {
    const writable = server && !server.is_shared && !server.read_only;
    const canManageDiscovery =
      writable &&
      this.inventoryReady &&
      !this.loading &&
      (server.connection_mode !== 'per_member' ||
        (this.setStatus === 'ready' &&
          (this.memberAccess === undefined ||
            this.memberAccess?.can_manage === true)));
    const diagnostic = incompleteSignIn(server);
    const oauthPending =
      server?.auth_type === 'oauth' && server.connection_state !== 'connected';
    // The routed guide also clears inventoryReady during its read. Reserve
    // the existing shared-service row only, never authority to run an action.
    const keepRow =
      this.loading &&
      this.pending?.discoveryId === server?.id &&
      writable &&
      server.status === 'active' &&
      server.connection_mode !== 'per_member' &&
      !oauthPending &&
      this.can('manage_mcp_servers');
    return html`
      <li>
        <h3>Choose and connect a service</h3>
        <p>
          With shared sign-in, calls use the account’s saved provider identity.
          With individual sign-in, Preloop uses a discovery connection to list
          tools and each member authorizes their own provider identity to use
          them.
        </p>
        ${
          this.servers.length
            ? html`
                <label>
                  Service
                  <select
                    .value=${this.serverId}
                    @change=${(event: Event) => {
                      this.send(
                        'setup-select-server',
                        (event.target as HTMLSelectElement).value
                      );
                    }}
                  >
                    <option value="">Choose a service</option>
                    ${this.servers.map((row) => html`<option value=${row.id} .selected=${row.id === this.serverId}>${row.name}</option>`)}
                  </select>
                </label>
              `
            : nothing
        }
        <p role="status">
          ${
            !this.inventoryReady && !keepRow
              ? 'Blocked: service inventory is unavailable.'
              : !server
                ? this.servers.length
                  ? 'Choose an existing service to resume.'
                  : this.can('create_mcp_servers')
                    ? 'No service added yet. Choose a provider from the catalog or enter its MCP endpoint.'
                    : 'Blocked: no service is available to you. Ask an administrator to set one up.'
                : server.status === 'disabled'
                  ? 'Blocked: this service is disabled.'
                  : oauthPending
                    ? (member && diagnostic
                        ? 'Discovery · ' + diagnostic
                        : diagnostic) ||
                      (server.connection_state === 'connecting'
                        ? member
                          ? 'Discovery sign-in in progress.'
                          : 'Provider sign-in in progress.'
                        : 'Blocked: provider sign-in is required before discovery.')
                    : server.status !== 'active'
                      ? 'Blocked: discovery could not connect to this service.'
                      : member
                        ? 'Discovery is active.'
                        : server.auth_type === 'none'
                          ? 'Discovery connected. This service does not use provider sign-in.'
                          : 'Discovery connected using the shared provider identity.'
          }
        </p>
        ${member && this.inventoryReady ? html`<p role="status">Your connection · ${member.label}</p>` : nothing}
        <div
          class="actions"
          @pointerdown=${this.rememberPress}
          @keydown=${this.preventBusyKey}
        >
          ${
            (this.inventoryReady || keepRow) && this.can('create_mcp_servers')
              ? html`<sl-button
                  size="small"
                  aria-disabled=${!this.inventoryReady}
                  @click=${(event: MouseEvent) => {
                    if (this.inventoryReady && !this.heldPress(event))
                      this.send('setup-add-server');
                  }}
                  >Add a service</sl-button
                >`
              : nothing
          }
          ${
            canManageDiscovery &&
            this.discoveryActions?.signIn !== false &&
            server.status !== 'disabled' &&
            oauthPending &&
            (diagnostic || server.connection_state !== 'connecting') &&
            canManageServer(
              this.user?.permissions,
              this.user?.id,
              server,
              'edit_mcp_servers'
            ) &&
            !!this.user
              ? html`<sl-button
                  size="small"
                  @click=${() => this.send('setup-connect-server', server.id)}
                  >${diagnostic ? 'Retry' : 'Start discovery sign-in'}</sl-button
                >`
              : nothing
          }
          ${
            canManageDiscovery &&
            this.discoveryActions?.edit !== false &&
            server.status === 'error' &&
            canManageServer(
              this.user?.permissions,
              this.user?.id,
              server,
              'edit_mcp_servers'
            ) &&
            !!this.user
              ? html`<sl-button
                  size="small"
                  @click=${() => this.send('setup-edit-server', server.id)}
                  >Edit connection</sl-button
                >`
              : nothing
          }
          ${
            (canManageDiscovery || keepRow) &&
            this.discoveryActions?.scan !== false &&
            server.status !== 'disabled' &&
            !oauthPending &&
            canManageServer(
              this.user?.permissions,
              this.user?.id,
              server,
              'manage_mcp_servers'
            ) &&
            !!this.user
              ? html`<sl-button
                  size="small"
                  data-discovery
                  aria-disabled=${this.refreshing}
                  ?loading=${this.refreshing}
                  @click=${(event: MouseEvent) => {
                    if (
                      canManageDiscovery &&
                      !this.refreshing &&
                      !this.heldPress(event)
                    )
                      this.send('setup-scan-server', server.id);
                  }}
                  >Refresh discovery</sl-button
                >`
              : nothing
          }
          ${
            this.inventoryReady &&
            member?.action &&
            !this.loading &&
            server &&
            server.status !== 'disabled'
              ? html`<sl-button
                  size="small"
                  @click=${() => {
                    this.personalServerId = server.id;
                    this.send('setup-personal-action', server.id);
                  }}
                  >${member.connected ? 'Manage my provider sign-in' : member.action}</sl-button
                >`
              : nothing
          }
          <sl-button
            size="small"
            aria-disabled=${this.refreshing}
            ?loading=${this.refreshing}
            @click=${(event: MouseEvent) => {
              if (!this.heldPress(event)) void this.refresh();
            }}
            >Refresh setup status</sl-button
          >
        </div>
      </li>
    `;
  }

  private async closePersonalSignIn(event: Event): Promise<void> {
    if (event.target !== event.currentTarget) return;
    this.personalServerId = '';
    this.send('setup-personal-finished');
    await this.refreshAccess();
  }

  // Loading in Shoelace is visual. Keep focus and tab order, but ignore
  // a press that began while busy even if the reply precedes its release.
  private rememberPress(event: PointerEvent): void {
    const button = event.target as HTMLElement;
    this.heldButton = button.ariaDisabled === 'true' ? button : null;
  }

  private heldPress(event: MouseEvent): boolean {
    return (
      !this.isConnected ||
      !(event.currentTarget as HTMLElement).isConnected ||
      (event.detail > 0 && this.heldButton === event.currentTarget)
    );
  }

  private preventBusyKey(event: KeyboardEvent): void {
    if (
      (event.key === 'Enter' || event.key === ' ') &&
      (event.target as HTMLElement).ariaDisabled === 'true'
    )
      event.preventDefault();
  }

  /** Only restore a completed observation for the same verified client setup. */
  private verificationScope(): string | undefined {
    const user = this.user;
    if (
      !hasConsoleIdentity(user) ||
      user.enroll_only ||
      this.setStatus !== 'ready' ||
      !this.memberAccess ||
      assignmentBlocker(this.memberAccess)
    )
      return;
    const { server, set, blocker } = this.setupContext();
    if (!server || blocker) return;
    return JSON.stringify([
      user.account_id,
      user.id,
      user.person_id,
      user.is_account_owner,
      user.is_superuser,
      user.permissions?.slice().sort(),
      user.team_ids?.slice().sort(),
      this.memberAccess,
      this.assignedSlug,
      this.assignments,
      server.id,
      server.connection_mode,
      server.auth_type,
      server.is_shared,
      server.read_only,
      server.member_connection_state,
      set,
    ]);
  }

  private async refresh(): Promise<void> {
    if (this.refreshing || !this.user || !this.signedIn) return;
    const scope = this.clients && !this.checking && this.verificationScope();
    // The guide and the saved-set editor must see the same refresh.
    this.pending = {
      user: this.user,
      discoveryId: this.renderRoot.querySelector('[data-discovery]')
        ? this.serverId
        : undefined,
    };
    if (scope && this.clients) {
      // Keep the check button anchored without leaving commands or results
      // in the DOM while the host and the saved sets are being rechecked.
      const guide = this.renderRoot.querySelector('ol')!;
      const [, limits, client] = guide.children;
      this.pending.verification = {
        scope,
        clients: this.clients,
        heights: {
          guide: guide.getBoundingClientRect().height,
          scope: limits.getBoundingClientRect().height,
          client: client.getBoundingClientRect().height,
        },
      };
    }
    this.clearVerification();
    const sets = toolSetRequest<ToolSet[]>('', 'GET', undefined, 'no-store');
    this.dispatchEvent(new CustomEvent('setup-refresh', { detail: sets }));
    await this.refreshAccess(sets);
  }

  private reserveHeight(
    section: 'guide' | 'scope' | 'client'
  ): string | typeof nothing {
    const height = this.pending?.verification?.heights[section];
    return height ? `min-height: ${height}px` : nothing;
  }

  private renderScope(tools: ToolWithRules[], sets: ToolSet[]) {
    // A bookmark names the service before its inventory has loaded.
    const chosen = !!this.serverId || !!this.pending;
    const openSets = html`<a
      href=${this.toolSetsHref || '#mcp-setup-tool-sets'}
      @click=${(event: Event) => {
        if (this.toolSetsHref) return;
        event.preventDefault();
        this.send('setup-open-tool-sets');
      }}
      >Open Tool sets</a
    >`;
    const noHints = tools.filter(
      (tool) => tool.read_only_hint !== true && !tool.code_inspection
    ).length;
    return html`
      <li style=${this.reserveHeight('scope')}>
        <h3>Limit tool access</h3>
        ${
          this.assignments.length
            ? html`<div class="limits">
                <strong>Your tool sets</strong>
                ${this.assignments.map((set) => html`<div>${set.name} · ${set.source === 'team' ? 'Team ' + set.label : 'Direct assignment'}${set.enabled ? '' : ' · Disabled'}</div>`)}
                <p>
                  Every assigned set must allow the call. Choosing an endpoint
                  can only narrow access. Account rules and upstream permissions
                  still apply.
                </p>
              </div>`
            : nothing
        }
        <p role="status">
          ${
            !chosen
              ? 'Choose a service in step 1. Its tools and saved tool sets then show here.'
              : tools.length
                ? `${tools.length} enabled ${tools.length === 1 ? 'tool' : 'tools'} discovered. Strict read-only excludes ${noHints} without an explicit read-only hint.`
                : 'No enabled tools found for the selected service.'
          }
        </p>
        <p ?hidden=${!chosen}>
          Read-only hints come from the provider. A tool that runs code or
          accepts opaque instructions may perform many operations inside a
          single call. Keep it out of the set or require approval for the entire
          call.
        </p>
        ${
          this.setStatus === 'ready' && !this.pending
            ? !chosen
              ? openSets
              : html`<p>
                    In Tool sets, select individual tools when creating the set.
                    ${
                      this.toolSetsHref
                        ? html`Choose <strong>Strict read-only</strong> or
                            <strong>Writes need approval</strong>.`
                        : html`Choose <strong>Read-only</strong> or set
                            <strong>Require approval</strong> on tools that can
                            make changes.`
                    }
                    Approval requires a working approval route. Assign the set
                    to the caller to restrict access across endpoints.
                  </p>
                  ${openSets}
                  <label>
                    Saved tool set for this client
                    <select
                      .value=${sets.some((row) => row.id === this.selectionId && row.slug === this.slug) ? this.slug : ''}
                      @change=${(event: Event) => {
                        this.slug = (event.target as HTMLSelectElement).value;
                        this.selectionId =
                          sets.find((row) => row.slug === this.slug)?.id ?? '';
                        this.clients = null;
                        this.clientError = false;
                      }}
                    >
                      <option value="">Choose a scoped set</option>
                      ${sets.map((set) => html`<option value=${set.slug} .selected=${set.slug === this.slug && set.id === this.selectionId}>${set.name}</option>`)}
                    </select>
                  </label>
                  ${sets.length ? nothing : html`<p>No enabled set with individual tools for this service. ${this.toolSetsHref ? html`After saving, select <strong>Continue connection setup</strong>.` : 'Refresh setup status after saving changes.'}</p>`}`
            : html`<p role="status">
                ${
                  this.assignmentBlocker ||
                  (this.setStatus === 'denied'
                    ? this.assignedSlug
                      ? 'Your assigned tool sets limit access through this endpoint.'
                      : 'An account administrator can grant individual tools or assign a restricted tool set. The account endpoint uses your current access, which may include other tools.'
                    : this.setStatus === 'error'
                      ? 'Blocked: tool sets could not be loaded. Refresh setup status to retry.'
                      : 'Checking tool set access…')
                }
              </p>`
        }
      </li>
    `;
  }

  private clientBlocker(
    server: MCPServer | undefined,
    member: MemberConnection | undefined,
    set: ToolSet | undefined,
    discovered: number,
    eligible: number
  ): string {
    if (this.pending) return 'Checking access…';
    if (this.assignmentBlocker) return this.assignmentBlocker;
    if (!this.inventoryReady) return 'Service inventory is unavailable.';
    if (!server) return 'Choose a service first.';
    if (this.memberAccess !== undefined) {
      if (this.loading) return 'Checking access…';
      if (
        !this.memberAccess ||
        !Array.isArray(this.memberAccess.assignments) ||
        (this.memberAccess.assignments[0]?.slug ?? '') !== this.assignedSlug ||
        this.memberAccess.assignments.some((set) => !set.enabled || !set.slug)
      )
        return 'Your tool set access is unavailable. Refresh setup status.';
      if (this.setStatus === 'denied' && this.memberAccess.can_manage)
        return 'Could not verify the selected tool set. Refresh setup status.';
    }
    if (
      server.status !== 'active' ||
      (server.auth_type === 'oauth' && server.connection_state !== 'connected')
    ) {
      return 'Connect this service for discovery first.';
    }
    if (
      server.connection_mode === 'per_member' &&
      (!personalServer(server) || !knownState(server.member_connection_state))
    )
      return 'Your connection status is unavailable. Refresh setup status.';
    if (server.connection_mode === 'per_member' && !member?.connected)
      return 'Authorize your own provider sign-in first.';
    if (!discovered)
      return 'Enable or discover at least one tool for this service.';
    if (this.setupBlocked) return 'Check tool set access before connecting.';
    if (!eligible)
      return 'No tools from this service are confirmed in all your assigned sets. Check What you can call or ask an account admin.';
    if (this.setStatus === 'loading') return 'Checking tool set access…';
    if (this.setStatus === 'error')
      return 'Refresh setup status to check tool set access again.';
    if (this.slug && !set)
      return 'This tool set is unavailable. Choose a scoped set again.';
    if (this.setStatus === 'ready' && !set)
      return 'Choose a scoped set in Limit tool access. Open Tool sets to create one if needed.';
    return '';
  }

  private copyBlock(value: string, label: string): unknown {
    return html`<div class="copy">
      <pre><code>${value}</code></pre>
      <sl-copy-button .value=${value} copy-label=${label}></sl-copy-button>
    </div>`;
  }

  private managedSetup(set?: ToolSet): unknown {
    if (
      !this.memberAccess ||
      !this.canRegister ||
      !this.can('manage_own_agents') ||
      ((set || this.assignedSlug) && !this.memberAccess.can_manage)
    )
      return nothing;
    const close = (): void => {
      this.managed = false;
      this.renderRoot.querySelector<HTMLElement>('[data-managed]')?.focus();
    };
    return html`<sl-button
        size="small"
        data-managed
        @click=${() => (this.managed = true)}
      >
        Set up a managed agent
      </sl-button>
      ${
        this.managed
          ? html`<sl-dialog
              open
              label="Set up a managed agent"
              @sl-request-close=${(event: Event) => {
                if (event.target === event.currentTarget) close();
              }}
            >
              <preloop-deploy-wizard
                .initialPath=${'custom'}
                .initialUsage=${'mcp'}
                .initialSet=${set ?? null}
                .initialSetSlug=${set?.slug ?? ''}
                .initialSetId=${set?.id ?? ''}
                .mcpMode=${this.mcpMode}
                @deploy-cancel=${close}
                @deploy-wizard-done=${close}
              ></preloop-deploy-wizard>
            </sl-dialog>`
          : nothing
      }`;
  }

  private renderClient(set: ToolSet | undefined, blocker: string) {
    const slug = set?.slug || this.assignedSlug;
    const url = blocker ? '' : mcpEndpoint(slug, this.mcpMode);
    const config =
      blocker || this.client === 'other'
        ? {
            code: url,
            instructions:
              'Add this URL as a Streamable HTTP MCP server in an OAuth-capable app. Sign in to Preloop when prompted.',
          }
        : mcpSignInSetup(
            MCP_SETUP_CLIENTS[this.client],
            window.location.origin,
            'project',
            url
          );
    return html`
      <li style=${this.reserveHeight('client')}>
        <h3>Connect a client app</h3>
        <p>
          The client is the app making the MCP request. It signs in as your
          Preloop membership. A managed agent is a separate identity that can be
          granted its own access. This setup needs no model routing or Preloop
          CLI.
        </p>
        ${
          !blocker
            ? html`<label>
                  Client app
                  <select
                    .value=${this.client}
                    @change=${(event: Event) => {
                      this.client = (event.target as HTMLSelectElement)
                        .value as typeof this.client;
                    }}
                  >
                    <option value="other">Custom MCP client</option>
                    ${Object.entries(MCP_SETUP_CLIENTS).map(([id, name]) => html`<option value=${id}>${name}</option>`)}
                  </select>
                </label>
                ${this.memberAccess ? mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode)) : nothing}
                ${this.memberAccess && config.code !== url ? this.copyBlock(url, 'Copy endpoint') : nothing}
                ${this.copyBlock(config.code, 'Copy client configuration')}
                <p>${config.instructions}</p>
                ${this.managedSetup(set)}`
            : html`<p role="status">${blocker}</p>`
        }
      </li>
    `;
  }

  private renderVerification() {
    return html`
      <li>
        <h3>Verify the connection</h3>
        ${
          this.mcpMode === 'code'
            ? html`<p>
                Use <code>search</code> and <code>execute</code> to read data.
                Check the result in your client.
              </p>`
            : this.mcpMode === 'discovery'
              ? html`<p>
                  Use <code>search_tools</code> to find an expected read and
                  <code>call_tool</code> to request it. This mode does not scan
                  the service or change access. Check the result in your client.
                  Activity alone does not confirm success.
                </p>`
              : html`<p>
                  From the client, list the tools at the configured endpoint.
                  This check sends no tool call. Confirm the tools you expect
                  appear. For a first tool event, use an operation you know only
                  reads data and inspect its result. Use audit to review what
                  was allowed or blocked.
                </p>`
        }
        <div class="actions">
          <sl-button
            size="small"
            ?loading=${this.checking || !!this.pending?.verification}
            aria-disabled=${this.checkingBlocked}
            @pointerdown=${this.rememberPress}
            @keydown=${this.preventBusyKey}
            @click=${(event: MouseEvent) => {
              if (!this.heldPress(event)) void this.checkClient();
            }}
            >Check client activity</sl-button
          >
          <a href=${consoleHref('/console/tools?tab=clients')}
            >Connected clients</a
          >
        </div>
        <div role="status">
          ${this.clientError ? html`<p>Blocked: client activity could not be loaded. Try again.</p>` : nothing}
          ${
            this.clients
              ? this.clients.length
                ? html`<dl>
                      ${this.clients.map(
                        (row) =>
                          html` <dt>${row.client_name || 'MCP client'}</dt>
                            <dd>
                              ${
                                row.first_use
                                  ? this.memberAccess
                                    ? 'Activity observed. This app made an authenticated request.'
                                    : 'Connection verified: Preloop observed an authenticated request from this app.'
                                  : 'Authorized · unverified. Preloop is waiting for an authenticated request.'
                              }
                              ${
                                row.tool_calls
                                  ? html` ${row.tool_calls} tool calls recorded.
                                    Check the result in your client.
                                    ${
                                      this.can('view_audit_logs')
                                        ? html`<a
                                            href=${auditHref({ eventType: 'tool_call', userId: row.user_id })}
                                            >Find tool events in audit</a
                                          >`
                                        : nothing
                                    }`
                                  : nothing
                              }
                            </dd>`
                      )}
                    </dl>
                    <p>
                      Client activity is for your sign-in across MCP endpoints.
                      Check the client’s tool list and the audit result to
                      confirm this service and scope.
                    </p>`
                : html`<p>No authorized client found for your sign-in yet.</p>`
              : nothing
          }
        </div>
      </li>
    `;
  }

  private setupContext() {
    const server = this.servers.find((row) => row.id === this.serverId);
    const tools = server ? this.availableTools(server.id) : [];
    const eligible = this.assignments.length
      ? tools.filter((tool) => tool.in_tool_sets === true)
      : tools;
    const sets = this.scopedSets(this.serverId, eligible);
    const set = sets.find(
      (row) => row.slug === this.slug && row.id === this.selectionId
    );
    const member =
      server && personalServer(server)
        ? memberConnection(
            server.member_connection_state,
            server.member_sign_in_error
          )
        : undefined;
    const blocker = this.clientBlocker(
      server,
      member,
      set,
      tools.length,
      eligible.length
    );
    return { server, member, tools, sets, set, blocker };
  }

  render() {
    const { server, member, tools, sets, set, blocker } = this.setupContext();
    return html`
      <section aria-labelledby="mcp-connection-title">
        <header>
          <h2 tabindex="-1" id="mcp-connection-title">
            Set up an MCP connection
          </h2>
          <sl-button
            size="small"
            variant="text"
            @click=${() => this.send('setup-close')}
            >Close setup</sl-button
          >
        </header>
        ${
          this.signedIn
            ? html`<ol style=${this.reserveHeight('guide')}>
                ${this.renderService(server, member)}
                ${this.renderScope(tools, sets)}
                ${this.renderClient(set, blocker)} ${this.renderVerification()}
              </ol>`
            : html`<p role="status">
                ${
                  this.loading
                    ? 'Loading your account…'
                    : 'Blocked: sign in with a console membership to set up MCP.'
                }
              </p>`
        }
      </section>
      ${
        this.personalServerId
          ? html`<sl-dialog
              open
              label="My provider sign-in"
              @sl-after-hide=${this.closePersonalSignIn}
            >
              <upstream-connections
                .serverId=${this.personalServerId}
              ></upstream-connections>
            </sl-dialog>`
          : nothing
      }
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'mcp-connection-setup': McpConnectionSetup;
  }
}
