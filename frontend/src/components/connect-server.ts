import './capability-extension';
import './upstream-connections';
import { css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import { scanMCPServer, type CatalogServer } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';
import type { ConsolePlan } from '../console-plan-api';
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
import { prefixFrom, serverNameFrom } from '../utils/server-catalog';
import {
  answerServerRequest,
  forgetServerRequest,
  keepServerRequest,
  keptServerRequest,
  readServerRequest,
  type ServerRequest,
} from '../utils/server-requests';
import {
  keepPlanReturn,
  planOf,
  planStepLink,
  rereadPlan,
  withPlan,
} from '../utils/plan-return';
import { showToast } from './confirm-dialog';
import { FormDraft } from '../controllers/form-draft';
import { plainAddress } from '../services/form-drafts';
import { INTERNAL_ADDRESS, withGuideLink } from '../utils/internal-address';
import { failureText, NOT_REACHED } from '../utils/save-failure';
import { MCPServerForm, normalizeToolPrefix } from './mcp-server-form';
import {
  toolsStyles,
  withMemberStates,
  request,
  DirectoryError,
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
  owner_user_id?: string | null;
  name: string;
  url?: string;
  transport?: string;
  tool_prefix?: string | null;
  status: string;
  last_scan_at?: string | null;
  connection_state?: ConnectionState | null;
  member_connection_state?: ConnectionState | null;
  member_sign_in_error?: string | null;
  connection_mode?: 'per_member' | 'shared';
  is_shared?: boolean;
  read_only?: boolean;
  auth_type?: string;
  agent_key_header?: string;
  grant_revision?: string;
  last_error?: string | null;
}

/** What a person entered. Keys and client secrets are never part of it. */
interface TypedServer {
  onlyMe?: boolean;
  entry?: string;
  name: string;
  url: string;
  prefix: string;
  transport: string;
  auth: string;
  header: string;
  mode: string;
  clientId: string;
  issuer: string;
  scope: string;
  checked: boolean;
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
  /** The waiting request this dialog answers; its server is filled in. */
  @property() request = '';
  @state() private asked?: ServerRequest;
  @state() private askedNotice = '';
  @state() private step = 0;
  @state() private impact?: Impact;
  @state() private saved?: Receipt;
  @state() private refreshed?: Receipt;
  @state() private verification?: {
    count: Totals;
    tools: ToolRoute[];
    time: string;
  };
  /** What the check knew about a private address, which it did not contact. */
  @state() private privateImpact?: Impact;
  /** The person goes on without a check of this address. */
  @state() private unchecked = false;
  private switching = false;
  /** The catalog entry of a draft, until the catalog is here. */
  private draftEntry = '';
  private readonly draft = new FormDraft<TypedServer>(this, {
    kind: 'server',
    read: () => ({
      onlyMe: this.onlyMe,
      entry: this._catalogEntry?.id ?? this.draftEntry,
      name: this.serverName,
      url: plainAddress(this.serverUrl.trim()),
      prefix: this.toolPrefix,
      transport: this.transport,
      auth: this.authType,
      header: this.agentKeyHeader,
      mode: this.connectionMode,
      clientId: this.oauthClientId,
      issuer: plainAddress(this.oauthIssuer.trim()),
      scope: this.oauthScope,
      checked: !!this.checkedUrl && this.checkedUrl === this.serverUrl,
      // Named so that the draft store leaves these out and says so.
      token: this.bearerToken,
      client_secret: this.oauthClientSecret,
      address_secret:
        this.serverUrl.trim() && !plainAddress(this.serverUrl.trim())
          ? 'left out'
          : '',
    }),
    address: () =>
      this.server
        ? ''
        : '/console/tools?dialog=connect' +
          (this.request
            ? '&server_request=' + encodeURIComponent(this.request)
            : ''),
  });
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
      .private {
        display: grid;
        gap: var(--sl-spacing-small);
        margin-top: var(--sl-spacing-medium);
      }
      .private small {
        color: var(--console-meta-color);
      }
      code,
      .reason {
        overflow-wrap: anywhere;
      }
      .facts {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      .facts small {
        color: var(--console-meta-color);
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.bearerToken = '';
    if (!this.resume && !this.sample && !this.request)
      this.putBack(this.server ? 'edit:' + this.server.id : 'new');
    if (!this.resume && !this.server) void this.loadConnections();
    if (this.resume) {
      this.step = 3;
      this.saved = { id: this.resume, name: 'Server', status: 'unknown' };
      void this.verify(false);
    }
    void focusTitle(this);
  }
  /** Put back what was typed. The server is checked again before saving. */
  private putBack(target: string): void {
    const typed = this.draft.begin(target);
    if (!typed) return;
    this._choosing = false;
    this.draftEntry = typed.entry ?? '';
    this.serverName = typed.name;
    this.serverUrl = typed.url;
    this.toolPrefix = typed.prefix;
    this.transport = typed.transport;
    this.authType = typed.auth;
    this.agentKeyHeader = typed.header;
    this.onlyMe = typed.onlyMe === true;
    this.connectionMode = typed.mode;
    this.oauthClientId = typed.clientId;
    this.oauthIssuer = typed.issuer;
    this.oauthScope = typed.scope;
    // Keep the sign-in choice when the same address is checked again.
    if (typed.checked) this.checkedUrl = typed.url;
  }
  private startOver(): void {
    this.onlyMe = false;
    this.draft.finish();
    this.draftEntry = '';
    if (this.server) {
      // The saved settings are not typed work, so they come first.
      this.fillFromServer();
      this.bearerToken = '';
      this.oauthClientSecret = '';
      this.checkedUrl = '';
      this.draft.begin('edit:' + this.server.id);
      this.go(0);
    } else {
      this._pickCatalog(null);
      this.step = 0;
      this._showCatalog();
      this.draft.begin(this.request ? 'request:' + this.request : 'new');
    }
    this.requestUpdate();
  }
  protected willUpdate(): void {
    if (this.draftEntry && this._catalogLoaded) {
      const entry = this._catalog.find((item) => item.id === this.draftEntry);
      if (entry) this._catalogEntry = entry;
      this.draftEntry = '';
    }
    if (this.sample && this._catalogLoaded && !this.askStarted) {
      this.askStarted = true;
      const entry = this._catalog.find((item) => item.sample);
      if (entry && this._choosing && !this.step) this._pickCatalog(entry);
    }
    if (this.request && this._catalogLoaded && !this.askStarted) {
      this.askStarted = true;
      void this.fillFromRequest();
    }
  }
  private askStarted = false;
  /** The request whose server the admin left for the list. */
  private leftRequest?: ServerRequest;
  private returned = false;
  /** Open on the sample server, not on the list. */
  @property({ type: Boolean }) sample = false;
  /** Start with the server a member asked for, not with the list. */
  private async fillFromRequest(): Promise<void> {
    try {
      const asked = await readServerRequest(this.request, this.lifetime.signal);
      if (
        this.lifetime.signal.aborted ||
        this.returned ||
        !this._choosing ||
        this.step
      )
        return;
      if (asked.state !== 'pending') {
        this.askedNotice = 'This request already has an answer.';
        return;
      }
      this.asked = asked;
      const entry = this._catalog.find((item) => item.id === asked.catalog_id);
      this._pickCatalog(entry ?? null);
      if (!entry) {
        this.serverName = asked.name;
        this.serverUrl = asked.url ?? '';
        this.toolPrefix = prefixFrom(asked.name);
      }
      this.putBack('request:' + this.request);
    } catch {
      if (!this.lifetime.signal.aborted)
        this.askedNotice =
          'Could not load the request. Choose the server here.';
    }
  }
  /** The server works now, so the people who asked for it can know. */
  private async answerRequest(server: string): Promise<void> {
    const request = this.asked?.id ?? keptServerRequest(server);
    if (!request) return;
    try {
      await answerServerRequest(request, { server_id: server });
      forgetServerRequest();
      this.asked = undefined;
      this.askedNotice = 'The people who asked for this server can see it now.';
    } catch (error) {
      this.askedNotice = `The server works, but the request still waits in the Inbox. ${(error as Error).message}`;
      if (!this.isConnected) showToast(this.askedNotice, 'warning');
    }
  }

  /** Another server is not an answer to the request, and starts clean. */
  protected _showCatalog(): void {
    this.returned = true;
    if (this.asked) {
      this.leftRequest = this.asked;
      this.askedNotice = `The request for ${this.asked.name} still waits in the Inbox.`;
      this.asked = undefined;
      forgetServerRequest();
    }
    this.privateImpact = undefined;
    this.unchecked = false;
    this.checkedUrl = this.suggestedName = '';
    super._showCatalog();
  }

  protected _pickCatalog(entry: CatalogServer | null): void {
    super._pickCatalog(entry);
    this.draft.settle();
    if (entry && entry.id === this.leftRequest?.catalog_id) {
      this.asked = this.leftRequest;
      this.leftRequest = undefined;
      this.askedNotice = '';
    }
    // Nothing to fill in and no sign-in to choose: go and look at it.
    if (
      entry?.auth_type === 'none' &&
      !Object.keys(entry.endpoint_options ?? {}).length
    )
      void this.check();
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
    this.refused = false;
    this.step = step;
    this.draft.stepped();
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
    this.serverName = this.serverName.trim() || serverNameFrom(url.href);
    const prefix = normalizeToolPrefix(this.toolPrefix);
    if (prefix && !/^[a-z0-9_]{1,32}$/.test(prefix)) {
      this.errorMessage =
        'Use up to 32 lowercase letters, digits or underscores for the prefix.';
      return;
    }
    this.isLoading = true;
    this.errorMessage = '';
    this.privateImpact = undefined;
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
      this.accept(result);
    } catch (error) {
      const refused = error instanceof DirectoryError ? error : undefined;
      if (refused?.code === 'private_address' && refused.detail?.impact)
        this.privateImpact = refused.detail.impact as Impact;
      else this.errorMessage = failureText(error, false);
    } finally {
      this.isLoading = false;
    }
  }
  /** Go on to the sign-in with what is known about this address. */
  private accept(result: Impact, unchecked = false): void {
    if (this.server?.connection_mode === 'per_member' && !result.can_manage) {
      this.errorMessage =
        'An account admin can edit this discovery connection.';
      return;
    }
    this.privateImpact = undefined;
    this.unchecked = unchecked;
    this.impact = result;
    if (
      (!this.server || this.server.url !== this.serverUrl) &&
      this.checkedUrl !== this.serverUrl
    ) {
      this.agentKeyHeader = this.server?.agent_key_header || 'Authorization';
      this.bearerToken = this.oauthClientSecret = '';
      // A server that answers without sign-in may still offer one.
      const open = this._catalogEntry?.auth_type === 'none' && !result.required;
      this.authType = open
        ? 'none'
        : result.oauth
          ? 'oauth'
          : this._catalogEntry?.auth_type === 'bearer' || result.required
            ? 'bearer'
            : 'none';
      this.connectionMode =
        !this.onlyMe && result.can_manage && this.authType !== 'none'
          ? 'per_member'
          : 'shared';
    }
    const first = this.checkedUrl !== this.serverUrl;
    this.checkedUrl = this.serverUrl;
    // The check chose the sign-in; only what a person typed makes a draft.
    if (!this.draft.kept) this.draft.settle();
    this.go(
      first && this._catalogEntry?.auth_type === 'none' && !result.required
        ? 2
        : 1
    );
  }
  /** Only for a private address: every other refusal has to be put right. */
  private privateNotice(): unknown {
    const impact = this.privateImpact;
    if (!impact) return nothing;
    return html`<div role="alert" class="private">
      <p>
        This address is on a private network, so it was not checked. You can
        connect it anyway. Preloop then contacts it when you save, and shows
        what the first scan finds.
      </p>
      <small
        >To have private addresses checked, an operator can allow the network
        with the setting <code>MCP_OAUTH_ALLOWED_CIDRS</code>.</small
      >
      <div>
        <sl-button
          size="small"
          data-unchecked
          @click=${() => this.accept(impact, true)}
          >${this.server ? 'Continue without checking' : 'Connect without checking'}</sl-button
        >
      </div>
    </div>`;
  }
  /** Why the server could not be read, in the words of the last attempt. */
  private get scanFailure(): string {
    return (this.saved?.status === 'error' && this.saved.last_error) || '';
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

  /** The server refused these settings and saved nothing. */
  @state() private refused = false;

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
    /** The server answered that it did not save this. */
    const refuse = (message: string): undefined => {
      if (current()) this.errorMessage = message;
    };
    if (!navigator.onLine) return refuse(NOT_REACHED);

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
    // The same settings would be refused again: they have to change first.
    if ([409, 422].includes(response.status)) this.refused = true;
    if (response.status === 409)
      return refuse(
        'This name or prefix is in use. Go back and choose a different one.'
      );
    if ([401, 403].includes(response.status)) return stop(access);
    if (response.status === 422) {
      const { detail } = await response.json().catch(() => ({}));
      return refuse(
        detail?.code === INTERNAL_ADDRESS && typeof detail.message === 'string'
          ? detail.message
          : 'The server settings were refused. Go back and check them again.'
      );
    }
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
    this.draft.finish();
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
    if (this.asked) keepServerRequest(this.asked.id, this.saved.id);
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
        request<{ items: ToolRoute[] }>(path + '&limit=5&sort=executors', opts),
      ]);
      if (opts.signal.aborted) return;
      this.verification = {
        count,
        tools: first.items,
        time: server.last_scan_at,
      };
      void this.answerRequest(id);
      this.plan = await rereadPlan(!!this.resume);
      if (opts.signal.aborted) return;
      this.dispatchEvent(new CustomEvent('inventory-change'));
    } catch {
      this.errorMessage =
        'Could not verify discovery. Check the connection and try again.';
      if (rescan) await this.readScanFailure();
    } finally {
      this.isLoading = false;
    }
  }
  /** A failed scan saves its reason on the server: show that one. */
  private async readScanFailure(): Promise<void> {
    const id = this.saved?.id;
    if (!id) return;
    const row = await request<Receipt>(
      '/mcp-servers/' + encodeURIComponent(id),
      { signal: this.lifetime.signal, cache: 'no-store' }
    ).catch(() => undefined);
    if (row?.id !== id || this.saved?.id !== id) return;
    this.saved = {
      ...this.saved,
      status: row.status,
      last_error: row.last_error,
    };
    if (this.scanFailure) this.errorMessage = '';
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
      >Review server preset</sl-button
    >`;
  }
  protected override restSaved(server: Receipt): boolean {
    if (
      this.server ||
      !this.canList ||
      !server?.last_scan_at ||
      server.status !== 'active'
    )
      return false;
    this.saved = server;
    this.draft.finish();
    this.go(3);
    void this.verify(false);
    return true;
  }

  private get scanAllowed(): boolean {
    return (
      this.canScan &&
      !!this.saved &&
      this.saved.transport !== 'rest-api' &&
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
  private suggestedName = '';
  /** The prefix follows the name of a new server until someone edits it. */
  private rename(name: string): void {
    if (
      !this.server &&
      !this._catalogEntry &&
      this.toolPrefix === prefixFrom(this.serverName)
    )
      this.toolPrefix = prefixFrom(name);
    this.serverName = name;
  }
  private serverFields(): unknown {
    const entry = this._catalogEntry;
    return html` ${entry ? this._catalogDetails(entry) : nothing}
      ${this.asked ? html`<p>Asked for: “${this.asked.reason}”</p>` : nothing}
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
        @sl-input=${(e: Event) => {
          this.serverUrl = value(e);
          this.privateImpact = undefined;
          if (
            !this.server &&
            !this._catalogEntry &&
            this.serverName === this.suggestedName
          ) {
            this.suggestedName = serverNameFrom(this.serverUrl);
            this.rename(this.suggestedName);
          }
        }}
      ></sl-input>
      <sl-input
        name="name"
        data-agent-field="name"
        ?data-agent-default=${this.serverName === this.suggestedName}
        required
        label="Display name"
        maxlength="255"
        .value=${this.serverName}
        @sl-input=${(e: Event) => this.rename(value(e))}
        @sl-focus=${(e: Event) => {
          // Typing replaces a suggestion instead of adding to it. A click sets
          // the cursor after this event, so select once more when it has,
          // unless the person has begun to type.
          const field = e.target as SlInput;
          const select = (): void => {
            if (this.serverName && this.serverName === this.suggestedName)
              field.select();
          };
          select();
          requestAnimationFrame(select);
        }}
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
    return html`${this.audience()}
      <p>
        ${this.onlyMe || this.server?.only_me ? 'Choose how you will sign in to' : 'Choose how people will sign in to'}
        ${this.serverName}.
      </p>
      ${this.unchecked ? html`<p>The address was not checked, so Preloop cannot suggest a sign-in. Choose the one this server needs.</p>` : nothing}
      <sl-select
        name="auth_type"
        label="Authentication"
        .value=${this.authType}
        @sl-change=${(e: Event) => {
          this.authType = value(e);
          this.bearerToken = '';
          this.oauthClientSecret = '';
          this.connectionMode =
            !this.onlyMe && this.impact?.can_manage && this.authType !== 'none'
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
        !this.onlyMe && this.authType !== 'none' && this.impact?.can_manage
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
      ${this._renderCredential()}
      ${this.server && this.server.url === this.serverUrl && this.server.auth_type === this.authType && this.authType !== 'none' ? html`<small>Leave secret fields blank to keep saved credentials.</small>` : nothing}
      ${this.authType === 'oauth' ? this.moreOptions(this._oauthFields(), !!this.impact?.can_manage) : nothing}`;
  }
  private consequence(): string {
    if (this.onlyMe || this.server?.only_me)
      return 'Only you and your personal agents can use this server. Account rules and approvals still apply.';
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
      ${this.unchecked ? html`<p>This address is on a private network and was not checked.</p>` : nothing}
      ${this._catalogEntry && !this.server ? this._catalogDetails(this._catalogEntry) : nothing}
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
  /** The plan as it stands after this server was scanned. */
  @state() private plan?: ConsolePlan;
  private get planRule(): string {
    return withPlan(
      '/console/rules?dialog=write&server=' + this.saved!.id,
      !!this.resume
    );
  }
  /** The plan's next step is this server's rule: offer it as the main action. */
  private get nextRule(): boolean {
    return (
      this.step === 3 &&
      !!this.verification &&
      this.canWrite &&
      !!planStepLink(this.plan, 'rule', !!this.resume)
    );
  }
  /** Inventory rows identify possible executors by name. Check the actual
   * inspection profile in the editor before making a coverage claim. */
  private protectScripts(): unknown {
    const row = this.saved;
    const scan = this.verification;
    if (
      !this.canWrite ||
      !row ||
      !scan ||
      row.status !== 'active' ||
      !row.account_id ||
      (row.auth_type === 'oauth' && row.connection_state !== 'connected') ||
      row.account_id !== currentConsoleSession()?.cache.scope.account ||
      row.last_scan_at !== scan.time ||
      scan.count.rules_available === false
    )
      return nothing;
    const executors = scan.tools.filter(
      (tool) =>
        tool.source_id === row.id &&
        tool.code_executor &&
        tool.upstream_name &&
        tool.is_enabled &&
        !tool.shared &&
        !tool.shadowed
    );
    if (!executors.length) return nothing;
    return html`<div class="facts">
      <strong>Review script access</strong>
      <p>
        For tools that run code, approval covers the whole script. Check
        inspection support before allowing reads. Search has separate rules.
      </p>
      ${executors.map((tool) => {
        // Anchor to the upstream route even if its display prefix changes.
        const params = new URLSearchParams({
          server: row.id,
          source: row.id,
          tool: row.id + '/' + tool.upstream_name,
        });
        return html`<a
          data-protect-executor
          href=${withPlan('/console/rules/edit?' + params, !!this.resume)}
          >Protect ${tool.name}</a
        >`;
      })}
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
              ${this.protectScripts()} ${this.presetAction()}`
          : html`
              <p role="status">
                ${this.saved?.status === 'unknown' ? 'Server status unavailable.' : this.scanFailure ? 'Server saved, but the scan failed.' : 'Server saved, discovery unverified.'}
              </p>
              ${this.scanFailure ? html`<p class="reason">${withGuideLink(this.scanFailure)}</p>` : nothing}
              ${!this.scanAllowed && this.saved?.status !== 'unknown' ? html`<p>Ask an account admin to check discovery.</p>` : nothing}
            `
      }
      <div class="links">
        ${
          r && this.canWrite && !this.nextRule
            ? html`<a
                href=${
                  planOf(!!this.resume)
                    ? this.planRule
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
  /** What the wait is for; the button alone only shows a spinner. */
  private get progress(): string {
    if (!this.isLoading) return '';
    const host = URL.parse(this.serverUrl)?.host || 'the server';
    if (this.step === 0)
      return `Asking ${host} how to sign in. This can take a few seconds.`;
    if (this.step === 2)
      return `Connecting to ${this.serverName} and reading its tools.`;
    return '';
  }

  render(): TemplateResult<1> {
    // Keep the verified state with only one focus trap and Escape handler.
    if (this.reviewing) return html``;
    const restApi = this.step === 3 ? undefined : this.restApiForm();
    if (restApi) return restApi;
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
      data-agent-form=${this.server || this.draft.restored ? nothing : 'server.connect'}
      data-agent-restored=${!this.server && this.draft.restored ? 'server.connect' : nothing}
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
          const saving = this.isLoading && this.step === 2;
          if (saving || this.draft.isStray(e)) return;
          this.draft.setAside();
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
        ${this.step < 3 ? this.draft.notice(() => this.startOver()) : nothing}
        ${this.savedConnection(this.step === 3 ? this.saved : (this.refreshed ?? this.server))}
        ${choosing ? this._renderCatalog() : this.step === 0 ? this.serverFields() : this.step === 1 ? this.signin() : this.step === 2 ? this.impactReview() : this.receipt()}
      </div>
      ${this.errorMessage ? html`<p role="alert">${withGuideLink(this.errorMessage)}</p>` : nothing}
      ${this.step === 0 ? this.privateNotice() : nothing}
      <p role="status" ?hidden=${!this.progress && !this.askedNotice}>
        ${this.progress || this.askedNotice}
      </p>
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
            ) {
              // After an unclear save the entries help to check or repeat it.
              if (this.unverifiedSave) this.draft.setAside();
              else this.draft.finish();
              this.closeModal();
            } else if (this.step === 0) this._showCatalog();
            else this.go(this.step - 1);
          }}
          >${this.nextRule ? 'Done' : this.unverifiedSave || this.step === 3 ? 'Close' : choosing || (this.step === 0 && this.server) ? 'Cancel' : 'Back'}</sl-button
        >
        ${
          this.nextRule
            ? html`<sl-button
                size="small"
                variant="primary"
                data-next
                href=${this.planRule}
                >Write a rule</sl-button
              >`
            : !choosing
              ? html`<sl-button
                  size="small"
                  variant="primary"
                  ?disabled=${this.unverifiedSave || this.refused}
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
