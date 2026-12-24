import './capability-extension';
import './upstream-connections';
import { css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { scanMCPServer } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import type { PresetDiscovery } from './plan-rule-review';
import {
  watchPendingSignIns,
  verifySignInViewer,
  temporarySignInFailure,
  memberConnection,
  knownState,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import {
  clearRuleSuggestions,
  rememberRuleSuggestions,
} from '../utils/pending-rule-suggestions';
import { formatLocalDateTime } from '../utils/date';
import { keepPlanReturn, planOf, withPlan } from '../utils/plan-return';
import { MCPServerForm, normalizeToolPrefix } from './mcp-server-form';
import {
  toolsStyles,
  withMemberStates,
  request,
  inventory,
  focusTitle,
  type Totals,
  type ToolRoute,
} from './tool-directory';

interface Impact {
  revision?: string;
  can_manage: boolean;
  sets: { name: string; assigned: number; future: boolean }[];
  connections: number | null;
  required?: boolean;
  oauth?: boolean;
}

interface Receipt {
  id: string;
  account_id?: string;
  owner_user_id?: string;
  name: string;
  url?: string;
  transport?: string;
  tool_prefix?: string | null;
  status: string;
  last_scan_at?: string;
  connection_state?: ConnectionState;
  member_connection_state?: ConnectionState | null;
  member_sign_in_error?: string | null;
  connection_mode?: 'per_member' | 'shared';
  is_shared?: boolean;
  read_only?: boolean;
  auth_type?: string;
  agent_key_header?: string;
  grant_revision?: string;
}

const value = (e: Event): string => (e.target as HTMLInputElement).value;

/** The classic and guided forms share catalog selection, write-only fields and OAuth. */
@customElement('connect-server')
export class ConnectServer extends MCPServerForm {
  @property({ type: Boolean }) canList = false;
  @property({ type: Boolean }) canScan = false;
  @property({ type: Boolean }) canWrite = false;
  @property({ type: Boolean }) reviewing = false;
  @property({ attribute: false }) reviewPreset?: (
    target: PresetDiscovery,
    opener: HTMLElement
  ) => void;
  @property() resume = '';
  @property() resumeMode?: Receipt['connection_mode'];
  @state() private step = 0;
  @state() private impact?: Impact;
  @state() private saved?: Receipt;
  @state() private refreshed?: Receipt;
  @state() private verification?: {
    count: Totals;
    tools: ToolRoute[];
    time: string;
  };
  private switching = false;
  private checkedUrl = '';
  private readonly lifetime = new AbortController();

  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      (this.saved ?? this.refreshed ?? this.server)?.member_connection_state ===
        'connecting' ||
      (this._choosing &&
        this.existingServers.some(
          (s) => s.member_connection_state === 'connecting'
        )),
    async (signal) => {
      const row = this.saved ?? this.refreshed ?? this.server;
      const step = this.step;
      const current = () =>
        !signal.aborted &&
        this.signInCurrent() &&
        !this.isLoading &&
        !this.oauthConnecting &&
        this.step === step &&
        row === (this.saved ?? this.refreshed ?? this.server);
      if (!current()) return;
      try {
        await verifySignInViewer(signal);
        if (!current()) return;
        if (!row) {
          const servers = await request<typeof this.existingServers>(
            '/mcp-servers',
            { signal, cache: 'no-store' }
          );
          if (!current()) return;
          const resolved = await withMemberStates(servers, signal);
          if (current()) this.existingServers = resolved;
          return;
        }
        const data = await request<Receipt>(
          '/mcp-servers/' + encodeURIComponent(row.id),
          { signal, cache: 'no-store' }
        );
        if (!current()) return;
        const [fresh] = await withMemberStates([data], signal);
        if (!current()) return;
        if (
          fresh.id !== row.id ||
          fresh.is_shared ||
          fresh.read_only ||
          fresh.status === 'disabled' ||
          fresh.connection_mode !== 'per_member' ||
          fresh.name !== row.name ||
          fresh.auth_type !== row.auth_type
        )
          throw new Error('Connection changed.');
        if (this.saved) this.saved = fresh;
        else this.refreshed = fresh;
      } catch (error) {
        if (!current() || temporarySignInFailure(error)) return;
        this.existingServers = [];
        this.connectionsNotice = 'Could not check existing connections.';
        if (row) this.closeModal();
      }
    },
    () => {
      this.existingServers = [];
      this.lifetime.abort();
      this.closeModal();
    }
  );

  static styles = [
    ...MCPServerForm.styles,
    ...toolsStyles,
    css`
      sl-input,
      sl-select {
        margin: 0;
      }
      p {
        margin: 0;
        line-height: 1.55;
      }
      upstream-connections {
        display: inline-block;
      }
      [slot='label'] small {
        display: block;
        font-weight: 400;
      }
      .catalog-choices {
        margin-top: var(--sl-spacing-medium);
      }
      .catalog-card {
        overflow-wrap: anywhere;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.bearerToken = '';
    if (!this.resume && !this.server) void this.loadConnections();
    if (this.resume) {
      this.step = 3;
      this.saved = { id: this.resume, name: 'Server', status: 'unknown' };
      void this.verify(false);
    }
    void focusTitle(this);
  }
  private async loadConnections(): Promise<void> {
    // The filtered inventory page cannot establish whether a server is connected.
    if (!this.canList) {
      this.connectionsNotice = 'You cannot view existing connections here.';
      return;
    }
    const { signal } = this.lifetime;
    this.connectionsNotice = 'Checking connections…';
    try {
      const rows = await request<typeof this.existingServers>('/mcp-servers', {
        signal,
        cache: 'no-store',
      });
      if (signal.aborted) return;
      const resolved = await withMemberStates(rows, signal);
      if (signal.aborted) return;
      this.existingServers = resolved;
      this.connectionsNotice = '';
    } catch {
      if (!signal.aborted)
        this.connectionsNotice = 'Could not check existing connections.';
    }
  }
  disconnectedCallback(): void {
    this.lifetime.abort();
    this.bearerToken = this.oauthClientSecret = '';
    super.disconnectedCallback();
  }
  private go(step: number): void {
    this.errorMessage = '';
    this.step = step;
    void focusTitle(this);
  }
  private async check(): Promise<void> {
    if (this.isLoading) return;
    const url = URL.parse(this.serverUrl.trim());
    if (
      !url ||
      !['http:', 'https:'].includes(url.protocol) ||
      url.username ||
      url.password ||
      url.hash
    ) {
      this.errorMessage =
        'Enter an HTTP or HTTPS server address without credentials or a fragment.';
      return;
    }
    this.serverUrl = url.href;
    this.serverName = this.serverName.trim() || url.hostname.split('.')[0];
    const prefix = normalizeToolPrefix(this.toolPrefix);
    if (prefix && !/^[a-z0-9_]{1,32}$/.test(prefix)) {
      this.errorMessage =
        'Use up to 32 lowercase letters, digits or underscores for the prefix.';
      return;
    }
    this.isLoading = true;
    this.errorMessage = '';
    try {
      const data = {
        url: this.serverUrl,
        name: this.serverName,
        tool_prefix: prefix || null,
      };
      const result = await request<Impact>(
        this.server
          ? '/mcp-servers/' + this.server.id + '/impact'
          : '/mcp-servers/check',
        {
          method: 'POST',
          body: JSON.stringify(data),
          signal: this.lifetime.signal,
        }
      );
      if (this.server?.connection_mode === 'per_member' && !result.can_manage)
        throw new Error('An account admin can edit this discovery connection.');
      this.impact = result;
      if (
        (!this.server || this.server.url !== this.serverUrl) &&
        this.checkedUrl !== this.serverUrl
      ) {
        this.agentKeyHeader = this.server?.agent_key_header || 'Authorization';
        this.bearerToken = this.oauthClientSecret = '';
        this.authType = result.oauth
          ? 'oauth'
          : this._catalogEntry?.auth_type === 'bearer' || result.required
            ? 'bearer'
            : 'none';
        this.connectionMode =
          result.can_manage && this.authType !== 'none'
            ? 'per_member'
            : 'shared';
      }
      this.checkedUrl = this.serverUrl;
      this.go(1);
    } catch (error) {
      this.errorMessage = (error as Error).message;
    } finally {
      this.isLoading = false;
    }
  }
  private review(): void {
    if (
      ['bearer', 'api_key'].includes(this.authType) &&
      !this.bearerToken.trim() &&
      (this.server?.auth_type !== this.authType ||
        this.server?.url !== this.serverUrl ||
        (this.server?.connection_mode === 'per_member' &&
          this.connectionMode === 'shared'))
    ) {
      this.errorMessage = 'Enter a new credential for this connection.';
      return;
    }
    if (this.authType === 'none' && this.impact?.required) {
      this.errorMessage = 'Choose a supported sign-in method.';
      return;
    }
    this.go(2);
  }

  protected get authorizationTarget(): string | undefined {
    return this.saved?.id ?? this.server?.id;
  }

  private async createReviewed(
    payload: Record<string, unknown>,
    current: () => boolean,
    matches: (saved: Receipt) => boolean
  ): Promise<Receipt | undefined> {
    const session = currentConsoleSession();
    const allowed = () =>
      session?.enabled &&
      currentConsoleSession() === session &&
      (session.permissions === null ||
        session.permissions.includes('create_mcp_servers'));
    const stop = (
      message = 'The server may have been saved. Close this dialog and refresh Tools. Check for the server or ask an account admin before trying again.'
    ): undefined => {
      if (current()) {
        this.unverifiedSave = true;
        this.bearerToken = this.oauthClientSecret = '';
        this.errorMessage = message;
      }
    };
    const access =
      'Check your sign-in and access with an account admin before connecting a server.';
    if (!session || !allowed()) return stop(access);

    // Older handlers ignore query options, even after a successful preview.
    const response = await this._api
      .fetchWithAuth(REST_API_PREFIX + '/mcp-servers/reviewed/create', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        noReplay: true,
        retryAuth: false,
        redirect: 'error',
        isCurrent: current,
        body: JSON.stringify(payload),
        signal: this.lifetime.signal,
      })
      .catch(() => undefined);
    if (!current()) return;
    if (!response || !allowed()) return stop();
    if ([404, 405].includes(response.status))
      return stop(
        'Connecting a server requires an updated API. Close this dialog and reopen it after the update.'
      );
    if (response.status === 409)
      return stop(
        'This name or prefix is in use. Close this dialog and start again with a different name or prefix.'
      );
    if ([401, 403].includes(response.status)) return stop(access);
    if (response.status === 422)
      return stop(
        'The server settings were refused. Close this dialog and check the settings again.'
      );
    if (response.status !== 201) return stop();

    const saved: Receipt | undefined = await response
      .json()
      .catch(() => undefined);
    if (!current()) return;
    const { scope } = session.cache;
    if (
      !allowed() ||
      typeof saved?.id !== 'string' ||
      !saved.id.trim() ||
      typeof saved.grant_revision !== 'string' ||
      !saved.grant_revision.trim() ||
      saved.account_id !== scope.account ||
      saved.owner_user_id !== scope.effectivePerson ||
      saved.name !== payload.name ||
      saved.url !== payload.url ||
      saved.transport !== payload.transport ||
      saved.tool_prefix !== payload.tool_prefix ||
      saved.auth_type !== payload.auth_type ||
      saved.connection_mode !== payload.connection_mode ||
      !['active', 'error'].includes(saved.status) ||
      !matches(saved)
    )
      return stop();
    return saved;
  }

  protected saveReviewed = async (
    payload: Record<string, unknown>,
    current: () => boolean,
    matches: (saved: Receipt) => boolean,
    startOAuth: boolean
  ): Promise<void> => {
    if (this.saved || this.step !== 2 || !current()) return;
    if (
      (this.server?.connection_mode === 'per_member' ||
        this.connectionMode === 'per_member') &&
      this.impact?.can_manage !== true
    )
      return;
    this.switching =
      this.server?.connection_mode === 'per_member' &&
      this.connectionMode === 'shared' &&
      this.authType === 'oauth';
    if (this.switching) payload.connection_mode = 'per_member';
    let result: Receipt;
    if (this.server) {
      result = await this._api.updateMCPServer(
        this.server.id,
        payload,
        current,
        {
          revision: this.impact?.revision ?? '',
          signal: this.lifetime.signal,
        }
      );
      if (!current() || this.step !== 2) return;
      if (!matches(result)) throw new Error('Check the saved settings.');
    } else {
      const created = await this.createReviewed(payload, current, matches);
      if (!created || !current() || this.step !== 2) return;
      result = created;
    }
    this.saved = result;
    this.bearerToken = this.oauthClientSecret = '';
    this.go(3);
    this.dispatchEvent(new CustomEvent('inventory-change'));
    if (
      this.authType === 'oauth' &&
      startOAuth &&
      result.status !== 'disabled' &&
      (this.switching || result.connection_state !== 'connected')
    ) {
      await this.authorize();
    } else if (
      !this.server &&
      result.status === 'active' &&
      result.last_scan_at
    ) {
      await this.verify(false);
    }
  };

  private async authorize(): Promise<void> {
    if (!this.saved || !this.isConnected) return;
    rememberRuleSuggestions(this.saved.id);
    keepPlanReturn();
    await this._startOAuthFlow(this.saved.id, this.switching);
    if (this.errorMessage) {
      clearRuleSuggestions();
      this.errorMessage =
        'Could not open provider sign-in. Use Sign in to try again.';
    }
  }
  private async verify(rescan: boolean): Promise<void> {
    if (!this.saved || (rescan && !this.scanAllowed)) return;
    this.verification = undefined;
    this.isLoading = true;
    this.errorMessage = '';
    try {
      const id = this.saved.id;
      const scan = rescan ? await scanMCPServer(id) : undefined;
      const opts = { signal: this.lifetime.signal, cache: 'no-store' as const };
      const [server] = await withMemberStates(
        [await request<Receipt>('/mcp-servers/' + id, opts)],
        opts.signal
      );
      if (opts.signal.aborted) return;
      if (
        server.id !== id ||
        (scan?.server_id != null && scan.server_id !== id) ||
        (scan?.scanned_at != null && scan.scanned_at !== server.last_scan_at) ||
        server.is_shared ||
        server.read_only ||
        server.status === 'disabled'
      ) {
        this.errorMessage = 'This server is unavailable.';
        return;
      }
      this.saved = server;
      if (
        server.status !== 'active' ||
        !server.last_scan_at ||
        (server.auth_type === 'oauth' &&
          server.connection_state !== 'connected')
      )
        return;
      const path =
        inventory + '?tools=true&server_id=' + encodeURIComponent(id);
      const [count, first] = await Promise.all([
        request<Totals>(path + '&count=true', opts),
        request<{ items: ToolRoute[] }>(path + '&limit=5', opts),
      ]);
      if (opts.signal.aborted) return;
      this.verification = {
        count,
        tools: first.items,
        time: server.last_scan_at,
      };
      this.dispatchEvent(new CustomEvent('inventory-change'));
    } catch {
      this.errorMessage =
        'Could not verify discovery. Check the connection and try again.';
    } finally {
      this.isLoading = false;
    }
  }
  /** Refresh coverage on the same receipt without scanning or leaving setup. */
  refreshCoverage(): void {
    if (this.verification) void this.verify(false);
  }

  private presetAction(): unknown {
    const row = this.saved;
    const verified = this.verification;
    if (
      !this.reviewPreset ||
      !row ||
      !verified ||
      row.account_id !== currentConsoleSession()?.cache.scope.account ||
      row.status !== 'active' ||
      row.last_scan_at !== verified.time ||
      !row.auth_type ||
      !row.connection_mode ||
      (this.resume &&
        (row.auth_type !== 'oauth' ||
          row.connection_mode !== this.resumeMode)) ||
      (row.auth_type === 'oauth' && row.connection_state !== 'connected') ||
      verified.count.rules_available === false ||
      !verified.count.total ||
      !verified.tools.length ||
      verified.tools.some((tool) => tool.source_id !== row.id || tool.shared)
    )
      return nothing;
    const target = {
      id: row.id,
      name: row.name,
      auth_type: row.auth_type,
      connection_mode: row.connection_mode,
      last_scan_at: verified.time,
      tools: verified.count.total,
    };
    return html`<sl-button
      data-preset
      size="small"
      @click=${(event: Event) => {
        if (
          row === this.saved &&
          verified === this.verification &&
          !this.isLoading
        )
          this.reviewPreset?.(target, event.currentTarget as HTMLElement);
      }}
      >Review read-only preset</sl-button
    >`;
  }
  private get scanAllowed(): boolean {
    return (
      this.canScan &&
      !!this.saved &&
      this.saved.status !== 'unknown' &&
      this.saved.status !== 'disabled' &&
      (this.saved.auth_type !== 'oauth' ||
        this.saved.connection_state === 'connected') &&
      (this.saved.connection_mode !== 'per_member' ||
        (this.impact?.can_manage ?? this.canManageDiscovery))
    );
  }

  // Refresh only the displayed facts. An open editor may have unsaved fields.
  private async refreshConnection(): Promise<void> {
    const row = this.saved ?? this.server;
    if (!row || this.isLoading) return;
    this.isLoading = true;
    try {
      const { signal } = this.lifetime;
      const [current] = await withMemberStates(
        [
          await request<Receipt>('/mcp-servers/' + encodeURIComponent(row.id), {
            signal,
            cache: 'no-store',
          }),
        ],
        signal
      );
      if (this.lifetime.signal.aborted) return;
      if (
        current.id !== row.id ||
        current.is_shared ||
        current.read_only ||
        current.status === 'disabled' ||
        current.connection_mode !== 'per_member' ||
        current.auth_type !== row.auth_type
      )
        throw new Error('Connection changed');
      if (this.saved) this.saved = current;
      else this.refreshed = current;
    } catch {
      if (!this.lifetime.signal.aborted) this.closeModal();
    } finally {
      this.isLoading = false;
    }
  }

  private savedConnection(row?: Receipt): unknown {
    if (
      !row ||
      row.connection_mode !== 'per_member' ||
      row.status === 'disabled' ||
      row.is_shared
    )
      return nothing;
    return html`<p>
        Your connection ·
        <upstream-connections .summary=${row}></upstream-connections>
      </p>
      ${
        row.auth_type === 'oauth'
          ? html`<p>
              Discovery · ${memberConnection(row.connection_state).label}
              ${
                this.canManageDiscovery &&
                this.authType === 'oauth' &&
                this.step === 0 &&
                knownState(row.connection_state)
                  ? html`<sl-button
                      size="small"
                      ?loading=${this.oauthConnecting}
                      @click=${async () => {
                        if (
                          !this.canManageDiscovery ||
                          this.oauthConnecting ||
                          this.isLoading ||
                          !this.signInCurrent() ||
                          this.server?.id !== row.id ||
                          this.step !== 0
                        )
                          return;
                        this.errorMessage = '';
                        rememberRuleSuggestions(row.id);
                        await this._startOAuthFlow(row.id);
                        if (this.errorMessage) {
                          clearRuleSuggestions();
                          this.errorMessage =
                            'Could not open discovery sign-in. Refresh and check this server.';
                        }
                      }}
                      >${row.connection_state === 'disconnected' ? 'Sign in for discovery' : 'Reconnect discovery'}</sl-button
                    >`
                  : nothing
              }
            </p>`
          : nothing
      }`;
  }
  private serverFields(): unknown {
    const entry = this._catalogEntry;
    return html` ${entry ? html`<p>${entry.description} <a href=${entry.docs_url} target="_blank" rel="noopener noreferrer">Setup guide</a></p>` : nothing}
      ${
        entry && Object.keys(entry.endpoint_options || {}).length
          ? html`<sl-select
              label="Tool layout"
              .value=${this.serverUrl}
              @sl-change=${(e: Event) => (this.serverUrl = value(e))}
            >
              <sl-option value=${entry.url}>Default</sl-option>
              ${Object.entries(entry.endpoint_options || {}).map(([label, url]) => html`<sl-option value=${url}>${label}</sl-option>`)}
            </sl-select>`
          : nothing
      }
      <sl-input
        name="url"
        required
        label="Server address"
        placeholder="https://example.com/mcp"
        .value=${this.serverUrl}
        @sl-input=${(e: Event) => (this.serverUrl = value(e))}
        @sl-change=${() => {
          const host = URL.parse(this.serverUrl)?.hostname.split('.')[0];
          if (host && !this.server && !this.serverName) {
            this.serverName = host;
            this.toolPrefix = host
              .toLowerCase()
              .replace(/[^a-z0-9_]/g, '_')
              .slice(0, 32);
          }
        }}
      ></sl-input>
      <sl-input
        name="name"
        required
        label="Display name"
        maxlength="255"
        .value=${this.serverName}
        @sl-input=${(e: Event) => (this.serverName = value(e))}
      ></sl-input>
      <sl-input
        name="tool_prefix"
        label="Tool prefix"
        maxlength="32"
        .value=${this.toolPrefix}
        @sl-input=${(e: Event) => (this.toolPrefix = value(e))}
      ></sl-input>
      <small>${this._prefixPreview()}</small>
      <details>
        <summary>More options</summary>
        <p>Streamable HTTP is the supported transport.</p>
        ${this.server ? html`<capability-extension name="resource-access" .context=${{ kind: 'mcp_server', resourceId: this.server.id }}></capability-extension>` : nothing}
      </details>`;
  }
  private signin(): unknown {
    return html`<p>Choose how people will sign in to ${this.serverName}.</p>
      <sl-select
        name="auth_type"
        label="Authentication"
        .value=${this.authType}
        @sl-change=${(e: Event) => {
          this.authType = value(e);
          this.bearerToken = '';
          this.oauthClientSecret = '';
          this.connectionMode =
            this.impact?.can_manage && this.authType !== 'none'
              ? 'per_member'
              : 'shared';
        }}
      >
        ${!this.impact?.required && this.server?.connection_mode !== 'per_member' ? html`<sl-option value="none">No sign-in</sl-option>` : nothing}
        ${this.impact?.oauth || this.server?.auth_type === 'oauth' ? html`<sl-option value="oauth">Provider sign-in</sl-option>` : nothing}
        <sl-option value="bearer">Bearer token</sl-option
        ><sl-option value="api_key">API key header</sl-option>
      </sl-select>
      ${
        this.authType !== 'none' && this.impact?.can_manage
          ? html` <sl-select
              label="Who signs in"
              name="connection_mode"
              .value=${this.connectionMode}
              @sl-change=${(e: Event) => (this.connectionMode = value(e))}
            >
              <sl-option value="per_member">Each member signs in</sl-option>
              <sl-option value="shared">Shared service connection</sl-option>
            </sl-select>`
          : nothing
      }
      <p>${this.consequence()}</p>
      ${this.connectionMode === 'per_member' ? html`<small>The discovery connection lists tools. Members connect separately to make calls. Assign service credentials to individual agents or keys in Connections.</small>` : nothing}
      ${this.impact?.can_manage ? this.agentKeyHeaderField() : nothing}
      ${this._renderCredential()}
      ${this.server && this.server.url === this.serverUrl && this.server.auth_type === this.authType && this.authType !== 'none' ? html`<small>Leave secret fields blank to keep saved credentials.</small>` : nothing}
      ${this.authType === 'oauth' ? html`<sl-details summary="More options">${this._oauthFields()}</sl-details>` : nothing}`;
  }
  private consequence(): string {
    return this.authType === 'none'
      ? 'The server will receive calls without a credential.'
      : this.connectionMode === 'per_member'
        ? 'Each person with access to ' +
          this.serverName +
          ' must sign in personally. Shared rules still apply.'
        : 'Everyone with access to ' +
          this.serverName +
          ' will use the same service connection.';
  }
  private impactReview(): unknown {
    const impact = this.impact!;
    return html`<p>${this.consequence()}</p>
      <small
        >${this.serverName} · ${this.serverUrl.split('?')[0]} ·
        ${this._prefixPreview()}</small
      >
      <h2>What this allows</h2>
      ${this.connectionMode === 'per_member' && this.authType === 'oauth' ? (!this.headerSupported ? html`<p>Header unavailable. This change leaves any saved agent key header in place.</p>` : html`<p>All dedicated keys on this server use ${!this.agentKeyHeader.trim() || this.agentKeyHeader.trim().toLowerCase() === 'authorization' ? 'a Bearer token in Authorization' : 'the raw key in ' + this.agentKeyHeader.trim()}. Member and service account sign-ins stay separate.</p>`) : nothing}
      ${this.server && this.server.connection_mode !== this.connectionMode ? html`<p>Changing sign-in may require new consent for ${impact.connections ?? 'existing'} connections.</p>` : nothing}
      ${impact.sets.map((set) => html`<div class="line"><strong>${set.name}</strong> ${set.assigned} assignments · ${set.future ? 'Includes future tools' : 'Named tools only'}</div>`)}
      ${!impact.sets.length ? html`<p>${this.server && !impact.can_manage ? 'An account admin can check affected tool sets.' : 'No existing tool set selects this server.'}</p>` : nothing}
      ${this.server && this.server.tool_prefix !== normalizeToolPrefix(this.toolPrefix) ? html`<p>Clients that call the old tool names will need the new prefix.</p>` : nothing}
      <div class="line">
        <sl-badge class="chip" pill variant="neutral">Cannot tell yet</sl-badge>
        Access also depends on the caller, discovered tools and provider
        permissions. No call has run.
      </div>`;
  }
  private receipt(): unknown {
    const r = this.verification;
    if (!r && this.isLoading)
      return html`<p role="status">Checking discovery…</p>`;
    return html`${
        r
          ? html` <p>
                <sl-badge class="chip" pill variant="success">Scanned</sl-badge>
                ${r.count.total} tools ·
                ${r.count.rules_available === false ? 'Unknown' : r.count.no_rule}
                without a rule
              </p>
              <small
                >${formatLocalDateTime(r.time)} · Last verified scan. No
                business call has run.</small
              >
              ${r.tools.map((t) => html`<div class="line">${t.name}<small>${t.read_hint ? 'Read hint' : 'No read hint'}</small></div>`)}
              ${this.presetAction()}`
          : html`
              <p role="status">
                ${this.saved?.status === 'unknown' ? 'Server status unavailable.' : 'Server saved, discovery unverified.'}
              </p>
              ${!this.scanAllowed && this.saved?.status !== 'unknown' ? html`<p>Ask an account admin to check discovery.</p>` : nothing}
            `
      }
      <div class="links">
        ${
          r && this.canWrite
            ? html`<a
                href=${
                  planOf(!!this.resume)
                    ? withPlan(
                        '/console/rules?dialog=write&server=' + this.saved!.id,
                        !!this.resume
                      )
                    : '/console/rules/edit?server=' + this.saved!.id
                }
                >Write a rule</a
              >`
            : nothing
        }
        <a href=${'/console/tools?server=' + this.saved!.id}
          >Open ${this.saved!.name}</a
        >
      </div>`;
  }
  render(): TemplateResult<1> {
    // Keep the verified state with only one focus trap and Escape handler.
    if (this.reviewing) return html``;
    const choosing = this.step === 0 && !this.server && this._choosing;
    const consent =
      this.saved?.status !== 'disabled' &&
      this.authType === 'oauth' &&
      (this.switching || this.saved?.connection_state !== 'connected');
    const label = [
      'Check server',
      'Review',
      this.server ? 'Save changes' : 'Connect a server',
      this.verification
        ? 'Done'
        : consent
          ? 'Sign in'
          : this.scanAllowed
            ? 'Scan tools'
            : 'Done',
    ][this.step];
    return html`<sl-dialog
      open
      data-console-form
      label="Connect a server"
      @sl-initial-focus=${(e: Event) => {
        e.preventDefault();
        void focusTitle(this);
      }}
      @sl-request-close=${(e: Event) => {
        if (e.target === e.currentTarget) {
          e.preventDefault();
          this.closeModal();
        }
      }}
    >
      <span slot="label"
        ><small
          >Step ${this.step + 1} of 4 ·
          ${['Server', 'Sign-in', 'Review', 'Verify'][this.step]}</small
        >${this.server ? 'Edit server' : 'Connect a server'}</span
      >
      <div
        class="fields"
        @member-connections-changed=${this.refreshConnection}
        ?inert=${this.isLoading}
        @sl-input=${() => (this.errorMessage = '')}
      >
        ${this.savedConnection(this.step === 3 ? this.saved : (this.refreshed ?? this.server))}
        ${choosing ? this._renderCatalog() : this.step === 0 ? this.serverFields() : this.step === 1 ? this.signin() : this.step === 2 ? this.impactReview() : this.receipt()}
      </div>
      ${this.errorMessage ? html`<p role="alert">${this.errorMessage}</p>` : nothing}
      <footer slot="footer">
        <sl-button
          size="small"
          ?disabled=${this.isLoading}
          @click=${() => {
            if (
              this.unverifiedSave ||
              this.step === 3 ||
              choosing ||
              (this.step === 0 && this.server)
            )
              this.closeModal();
            else if (this.step === 0) this._showCatalog();
            else this.go(this.step - 1);
          }}
          >${this.unverifiedSave || this.step === 3 ? 'Close' : choosing || (this.step === 0 && this.server) ? 'Cancel' : 'Back'}</sl-button
        >
        ${
          !choosing
            ? html`<sl-button
                size="small"
                variant="primary"
                ?disabled=${this.unverifiedSave}
                ?loading=${this.isLoading || this.oauthConnecting}
                @click=${() => {
                  if (this.step === 0) void this.check();
                  else if (this.step === 1) this.review();
                  else if (this.step === 2) void this.handleSave();
                  else if (label === 'Done') this.closeModal(true);
                  else if (consent) void this.authorize();
                  else void this.verify(true);
                }}
                >${label}</sl-button
              >`
            : nothing
        }
      </footer></sl-dialog
    >`;
  }
}
