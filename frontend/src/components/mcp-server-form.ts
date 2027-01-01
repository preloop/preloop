import {
  catalogIdForUrl,
  serverLogo,
  serverLogoStyles,
} from '../utils/server-logos';
import { currentConsoleSession } from '../console-session';
import { getConsoleAuthIdentity } from '../utils/console-auth-identity';
import { REST_API_PREFIX } from '../api-path';
import { confirmDialog } from './confirm-dialog';
import { audienceChoice } from './server-audience';
import { setupLink } from './upstream-connections';
import {
  CATALOG_CATEGORIES,
  catalogDate,
  matchesCatalog,
  serverNameFrom,
  signInWords,
} from '../utils/server-catalog';
import {
  LitElement,
  html,
  css,
  render,
  nothing,
  type TemplateResult,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import * as api from '../api';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import { withGuideLink } from '../utils/internal-address';
import { incompleteSignIn, isConnected } from '../utils/mcp-sign-in';
import type { MCPServer } from './mcp-server-card';
import { serverLocation } from '../utils/tools-organisation';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-panel/tab-panel.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import './capability-extension';
import './rest-api-form';
import { REST_TRANSPORT } from '../utils/rest-api';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { rememberRuleSuggestions } from '../utils/pending-rule-suggestions';
/**
 * The tool names agents will see for a prefix, as the server stores it: the
 * separator is added for the user, so trailing underscores are dropped.
 */
export function normalizeToolPrefix(prefix: string): string {
  return prefix.trim().replace(/_+$/, '');
}

interface ModeChange {
  review: string;
  grants: number;
  assignments: number;
  pending: number;
  callers: Array<{
    name: string;
    kind: 'member' | 'agent' | 'key' | 'client';
    principal_id: string;
    state: string;
  }>;
}

function connectionCounts({
  grants,
  assignments,
  pending,
}: ModeChange): string {
  const count = (n: number, label: string) =>
    n + ' ' + label + (n === 1 ? '' : 's');
  return (
    [
      count(grants, 'individual connection'),
      count(assignments, 'assignment'),
    ].join(', ') +
    ' and ' +
    count(pending, 'pending sign-in')
  );
}

async function connectionImpact(
  serverId: string,
  current: () => boolean,
  fetcher = api.fetchWithAuth
): Promise<ModeChange> {
  const response = await fetcher(
    REST_API_PREFIX + '/upstream-connections/' + serverId + '/mode-change',
    { cache: 'no-store', isCurrent: current, passive: true }
  );
  if (!response.ok)
    throw new Error(
      'Unable to check affected callers. Try again before changing mode.'
    );
  const reviewed: ModeChange = await response.json();
  const { callers, grants, assignments, pending, review } = reviewed;
  if (
    !/^[0-9a-f]{64}$/.test(review) ||
    !Array.isArray(callers) ||
    [grants, assignments, pending].some(
      (n) => !Number.isSafeInteger(n) || n < 0
    )
  )
    throw new Error('Review unavailable.');
  return reviewed;
}

/** Disabling a server also removes its individual connections. */
export async function changeServerStatus(
  row: {
    id: string;
    name: string;
    status: string;
    connection_mode?: string;
    grant_revision?: string;
    auth_type: string;
  },
  current: () => boolean
): Promise<boolean> {
  if (!current()) return false;
  const server: MCPServer = await api.getMCPServer(row.id, current);
  if (!current()) return false;
  if (
    !server.grant_revision ||
    (row.grant_revision && server.grant_revision !== row.grant_revision) ||
    !['shared', 'per_member'].includes(server.connection_mode ?? '') ||
    server.id !== row.id ||
    server.name !== row.name ||
    server.status !== row.status ||
    server.connection_mode !== row.connection_mode ||
    server.auth_type !== row.auth_type ||
    server.is_shared ||
    server.read_only
  )
    throw new api.ConnectionReviewUnavailable();
  const enable = server.status === 'disabled';
  const impact =
    !enable && server.connection_mode === 'per_member'
      ? await connectionImpact(row.id, current)
      : undefined;
  if (!current()) return false;
  const verb = enable ? 'Enable server' : 'Disable server';
  const accepted = await confirmDialog({
    title: verb + ' · ' + row.name,
    message: enable
      ? 'Calls can resume subject to existing rules.'
      : 'Calls to this server will stop.' +
        (impact ? ` This removes ${connectionCounts(impact)}.` : ''),
    confirmLabel: verb,
    variant: enable ? 'primary' : 'danger',
  });
  if (!accepted || !current()) return false;
  const status = enable ? 'active' : 'disabled';
  const saved: MCPServer = await api.updateMCPServer(
    row.id,
    {
      status,
      expected_grant_revision: server.grant_revision,
      ...(impact ? { expected_connection_review: impact.review } : {}),
    },
    current
  );
  if (!current()) return false;
  if (
    saved.id !== row.id ||
    saved.status !== status ||
    saved.connection_mode !== server.connection_mode ||
    saved.auth_type !== server.auth_type ||
    saved.read_only ||
    saved.is_shared ||
    !saved.grant_revision ||
    saved.grant_revision === server.grant_revision
  )
    throw new api.ConnectionReviewUnavailable();
  return true;
}

@customElement('mcp-server-form')
export class MCPServerForm extends LitElement {
  @property({ type: Boolean }) canManageDiscovery = false;
  @property({ type: Boolean }) focusTitle = false;

  @property({ type: Object })
  server: any = null;

  @state() protected connectionsNotice = '';
  @property({ attribute: false }) existingServers: MCPServer[] = [];

  /** Open the key field directly when recovering a failed sign-in. */
  @property({ type: Boolean }) useApiKey = false;

  /**
   * @internal
   */
  _api = api;

  @property({ type: Boolean })
  opened = true;

  @state()
  protected serverName = '';

  @state()
  protected serverUrl = '';

  @state()
  protected transport = 'http-streaming';

  @state()
  protected authType = 'none';

  @state() protected agentKeyHeader = 'Authorization';
  @state() protected onlyMe = false;

  protected audience() {
    if (this.server)
      return html`<p>
        Who can use this server ·
        ${this.server.only_me ? 'Only me' : 'Everyone in the account'}. Change
        this in Tools → Manage servers.
      </p>`;
    return audienceChoice(this.onlyMe, (mine) => {
      this.onlyMe = mine;
      if (mine) this.connectionMode = 'shared';
    });
  }

  @state() protected connectionMode = 'shared';

  @state()
  protected bearerToken = '';

  @state()
  protected toolPrefix = '';

  @state()
  protected isLoading = false;

  @state()
  protected errorMessage = '';

  @state() private accountName = 'this account';
  private manuallySelectedAuth = false;
  @state() private supportsAgentKeys = false;
  @state() protected unverifiedSave = false;

  /** A catalog capability cannot establish the saved header on an older detail. */
  protected get headerSupported(): boolean {
    return this.server
      ? !!this.server.grant_revision && !!this.server.agent_key_header
      : this.supportsAgentKeys;
  }

  private membership: string | null = null;
  private dispose?: () => void;
  private generation = 0;
  private editingId?: string;
  private editingRevision?: string;

  private readonly retire = (): void => {
    ++this.generation;
    this.membership = null;
    this.bearerToken = '';
    this.oauthClientSecret = '';
    this.opened = false;
  };

  private readonly authChanged = (event: Event): void => {
    if (
      !api.isTokenRefresh(event) ||
      this.membership !== getConsoleAuthIdentity()
    )
      this.retire();
  };

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this.authChanged);
    this.dispose?.();
    this.retire();
    super.disconnectedCallback();
  }

  private active(): boolean {
    return (
      this.isConnected &&
      this.editingId === this.server?.id &&
      this.editingRevision === this.server?.grant_revision &&
      this.opened &&
      !!this.membership &&
      this.membership === getConsoleAuthIdentity() &&
      !this.server?.read_only &&
      !this.server?.is_shared &&
      (this.canManageDiscovery ||
        (this.connectionMode !== 'per_member' &&
          this.server?.connection_mode !== 'per_member'))
    );
  }
  private authProbeGeneration = 0;
  @state() private probing = false;
  private authProbe?: Promise<void>;
  /** Save was pressed while the address was still being checked. */
  @state() private saveWaiting = false;
  @state() protected oauthClientId = '';
  @state() protected oauthClientSecret = '';
  @state() protected oauthIssuer = '';
  @state() protected oauthScope = '';
  @state() protected oauthConnecting = false;

  /** Well-known servers that can be added in one click. */
  @state() protected _catalog: api.CatalogServer[] = [];
  @state() protected _choosing = true;
  @state() protected _search = '';
  @state() private _category = '';
  @state() protected _catalogLoaded = false;
  @state() protected _catalogEntry: api.CatalogServer | null = null;
  /** The person chose to add a REST API instead of an MCP server. */
  @state() private addingRestApi = false;

  static styles = [
    consoleDialogStyles,
    serverLogoStyles,
    css`
      .error {
        color: var(--sl-color-danger-700);
        margin-top: 1rem;
      }
      sl-input,
      sl-select,
      sl-textarea {
        margin-bottom: 1rem;
      }
      .warnings {
        color: var(--sl-color-warning-700);
        background: var(--sl-color-warning-50);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
        margin-bottom: 1rem;
        font-size: 0.875rem;
      }
      sl-dialog {
        --width: 38rem;
      }
      .catalog-choices {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
        gap: var(--sl-spacing-small);
      }
      .catalog-card {
        display: grid;
        grid-template-columns: 2rem 1fr;
        align-content: start;
        gap: 0.25rem 0.6rem;
        padding: var(--sl-spacing-medium);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-small);
        background: transparent;
        color: inherit;
        text-align: left;
        font: inherit;
        cursor: pointer;
      }
      .catalog-actions {
        display: grid;
        grid-auto-columns: minmax(0, 1fr);
        grid-auto-flow: column;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }
      .catalog-actions button {
        grid-template-columns: minmax(0, 1fr);
        padding: var(--sl-spacing-small);
        overflow-wrap: anywhere;
      }
      .catalog-actions strong {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }
      .catalog-actions .initial {
        color: var(--sl-color-primary-600);
        font: 600 1rem var(--sl-font-mono);
      }
      .catalog-choices.compact {
        grid-template-columns: repeat(auto-fill, minmax(min(100%, 9rem), 1fr));
      }
      .categories + .compact {
        margin-top: var(--sl-spacing-small);
      }
      .compact .catalog-card {
        grid-template-columns: 1.75rem minmax(0, 1fr);
        gap: var(--sl-spacing-x-small);
        align-content: center;
        align-items: center;
        padding: var(--sl-spacing-small);
        min-height: 48px;
        overflow-wrap: anywhere;
      }
      .compact .initial {
        grid-row: auto;
        line-height: 1.75rem;
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hover-tint);
      }
      .catalog-facts {
        display: grid;
        gap: var(--sl-spacing-x-small);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      a.catalog-card {
        text-decoration: none;
      }
      .catalog-card:hover {
        background: var(--console-hover-tint);
      }
      .sample::part(base) {
        padding: 2px 8px;
        border: 0;
        font-size: 12px;
        font-weight: 500;
        color: var(--sl-color-neutral-800);
        background: color-mix(
          in srgb,
          var(--sl-color-neutral-500) 16%,
          transparent
        );
      }
      button.link {
        padding: 0;
        border: 0;
        background: none;
        color: var(--console-link-color, var(--sl-color-primary-600));
        font: inherit;
        text-decoration: underline;
        cursor: pointer;
      }
      .tool-names {
        display: block;
        font-family: var(--sl-font-mono);
        overflow-wrap: anywhere;
      }
      .categories {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small);
        margin: var(--sl-spacing-small) 0 0;
      }
      .categories button {
        min-height: 32px;
        padding: 0 var(--sl-spacing-small);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        background: transparent;
        color: inherit;
        font: inherit;
        font-size: var(--console-text-meta, 13px);
        cursor: pointer;
      }
      .categories button:hover {
        background: var(--console-hover-tint);
      }
      .categories button[aria-pressed='true'] {
        border-color: var(--sl-color-primary-600);
        color: var(--sl-color-primary-700);
        font-weight: 600;
      }
      .categories button:focus-visible,
      .catalog-card:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      @media (max-width: 767px), (pointer: coarse) {
        .categories button {
          min-height: 44px;
        }
      }
      .catalog-choices:not(.compact) .server-logo,
      .initial {
        grid-row: 1 / span 6;
      }
      .initial {
        font-weight: 600;
        text-align: center;
      }
      .catalog-card small,
      .catalog-note {
        color: var(--console-meta-color);
      }
      .catalog-card small {
        font-size: var(--console-text-meta, 13px);
      }
      .catalog-card strong {
        font-size: var(--console-text-card-title, 15px);
      }
      .catalog-note {
        font-size: var(--console-text-body, 14px);
        margin: 0.75rem 0 0;
      }
      .catalog-facts + sl-select {
        margin-top: var(--sl-spacing-medium);
      }
      .catalog-connect {
        font-size: var(--console-text-body, 14px);
        margin: 1rem 0;
      }
      sl-details.more-options > sl-input + sl-input {
        margin-top: var(--sl-spacing-medium);
      }
      sl-details.advanced {
        margin-bottom: 1rem;
      }
      .catalog-note a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }
      .prefix-preview code {
        font-family: var(--sl-font-mono);
      }
      .help-text {
        font-size: 0.875rem;
        color: var(--sl-color-neutral-600);
        margin-top: 0.25rem;
        margin-bottom: 1rem;
      }
      sl-textarea::part(base) {
        min-height: 120px;
      }
    `,
  ];

  connectedCallback() {
    super.connectedCallback();
    this.membership = getConsoleAuthIdentity();
    this.editingId = this.server?.id;
    this.editingRevision = this.server?.grant_revision;
    const generation = ++this.generation;
    this.dispose = currentConsoleSession()?.cache.onDispose(this.retire);
    window.addEventListener('auth-change', this.authChanged);
    void api
      .getAccountDetails()
      .then((account) => {
        this.accountName = account.organization_name || 'this account';
      })
      .catch(() => undefined);
    if (!this.server) {
      void this._api
        .getMcpServerCatalog((supported) => {
          if (generation === this.generation)
            this.supportsAgentKeys = supported;
        })
        .then(
          (catalog) => (this._catalog = Array.isArray(catalog) ? catalog : [])
        )
        .catch(() => (this._catalog = []))
        .finally(() => (this._catalogLoaded = true));
    }
    if (this.server) {
      if (this.useApiKey) {
        void this._api
          .getMcpServerCatalogEntry(this.server.id)
          .then((entry) => {
            if (entry?.url === this.serverUrl) this._catalogEntry = entry;
          })
          .catch(() => undefined);
      }
      this.fillFromServer();
    }
  }

  /** Show the settings as they are saved. */
  protected fillFromServer(): void {
    if (!this.server) return;
    this.agentKeyHeader = this.server.agent_key_header || 'Authorization';
    this.connectionMode = this.server.connection_mode || 'shared';
    this.serverName = this.server.name;
    this.serverUrl = this.server.url;
    this.transport = this.server.transport || 'http-streaming';
    this.authType = this.useApiKey ? 'bearer' : this.server.auth_type || 'none';
    this.bearerToken =
      this.server.auth_config?.token || this.server.auth_config?.api_key || '';
    this.toolPrefix = this.server.tool_prefix || '';
    this.oauthClientId = this.server.auth_config?.client_id || '';
    this.oauthIssuer = this.server.auth_config?.issuer || '';
    const scope =
      this.server.auth_config?.scope ?? this.server.auth_config?.scopes ?? '';
    this.oauthScope = Array.isArray(scope) ? scope.join(' ') : scope;
  }

  updated(changedProperties: Map<string, unknown>) {
    if (
      changedProperties.has('server') &&
      (this.editingId !== this.server?.id ||
        this.editingRevision !== this.server?.grant_revision)
    ) {
      this.closeModal();
      return;
    }
    if (
      !this.saveReviewed &&
      changedProperties.has('opened') &&
      this.opened &&
      !this.focusTitle
    ) {
      requestAnimationFrame(() => {
        const input = this.shadowRoot?.querySelector<SlInput>('sl-input');
        input?.focus();
      });
    }
  }

  private get guidedConnection() {
    return this.useApiKey || Boolean(this._catalogEntry && !this.server);
  }

  /** Whether this dialog can save a REST API, and not only ask for a server. */
  protected get offersRestApi(): boolean {
    return true;
  }

  /** New can keep the connection open to verify the published tools. */
  protected restSaved(_server: MCPServer): boolean {
    return false;
  }

  /** The form of a REST API, which replaces the form of an MCP server. */
  protected restApiForm(): TemplateResult<1> | undefined {
    if (!this.addingRestApi && this.server?.transport !== REST_TRANSPORT)
      return undefined;
    if (!this.opened) return html``;
    return html`<rest-api-form
      .server=${this.server}
      .canManageDiscovery=${this.canManageDiscovery}
      .back=${this.server ? undefined : () => this._showCatalog()}
      .confirmReset=${async (
        settings: { mode: string; authType: string },
        switching: boolean
      ) => {
        this.connectionMode = settings.mode;
        this.authType = settings.authType;
        const { id } = this.server;
        return this.confirmModeChange(id, switching, () => this.active());
      }}
      @rest-api-saved=${(event: CustomEvent<{ server: MCPServer }>) => {
        this.dispatchEvent(
          new CustomEvent(this.server ? 'server-updated' : 'server-added', {
            detail: event.detail,
          })
        );
        this.dispatchEvent(new CustomEvent('inventory-change'));
        if (!this.restSaved(event.detail.server)) this.closeModal(true);
      }}
      @close-form=${() => this.closeModal()}
    ></rest-api-form>`;
  }

  render() {
    const restApi = this.restApiForm();
    if (restApi) return restApi;
    const choosing = !this.server && this._choosing;
    const entry = this._catalogEntry;
    return html`
      <sl-dialog
        label=${this.useApiKey ? `Connect ${entry?.name || this.serverName}` : this.server ? 'Edit MCP Server' : entry ? `Connect ${entry.name}` : 'Add MCP Server'}
        ?open=${this.opened}
        @sl-input=${() => {
          if (!this.unverifiedSave) this.errorMessage = '';
        }}
        @sl-change=${() => {
          if (!this.unverifiedSave) this.errorMessage = '';
        }}
        @sl-request-close=${(event: Event) => {
          if (event.target === event.currentTarget) this.closeModal();
        }}
      >
        ${
          choosing
            ? this._renderCatalog()
            : html` ${
                  !this.server
                    ? html`<sl-button
                        size="small"
                        variant="text"
                        data-testid="change-server"
                        @click=${() => this._showCatalog()}
                      >
                        <sl-icon name="arrow-left" slot="prefix"></sl-icon
                        >Choose another server
                      </sl-button>`
                    : ''
                }
                ${this.useApiKey ? html`<p role="note">This changes how everyone connects to this server. To give one caller a key, open that caller’s connection settings.</p>` : ''}
                ${this.audience()}
                <sl-select
                  ?disabled=${this.onlyMe}
                  label="Connection mode"
                  name="connection_mode"
                  .value=${this.connectionMode}
                  @sl-change=${(e: Event) => {
                    this.connectionMode = (e.target as HTMLSelectElement).value;
                    if (
                      this.server?.connection_mode === 'per_member' &&
                      this.connectionMode === 'shared'
                    )
                      this.bearerToken = '';
                  }}
                >
                  <sl-option value="shared"
                    >${this.onlyMe || this.server?.only_me ? 'My connection' : 'Shared connection'}</sl-option
                  >
                  ${this.canManageDiscovery || this.server?.connection_mode === 'per_member' ? html`<sl-option value="per_member">Each member signs in</sl-option>` : ''}
                </sl-select>
                ${
                  this.connectionMode === 'per_member'
                    ? html` ${this.server?.connection_mode === 'per_member' ? html`<p>Your connection · <upstream-connections .summary=${this.server}></upstream-connections></p>` : ''}
                        ${this.moreOptions()}
                        <h3>Discovery connection</h3>
                        <p>
                          The discovery connection lists tools for the account.
                          Each member connects separately to call them. Agents
                          and keys need their own connection or a member’s
                          consent.
                        </p>`
                    : ''
                }
                ${
                  this.guidedConnection
                    ? html`
                        ${entry ? this._catalogDetails(entry) : ''}
                        ${
                          entry &&
                          !this.server &&
                          Object.keys(entry.endpoint_options || {}).length
                            ? html`<sl-select
                                label="Tool layout"
                                .value=${this.serverUrl}
                                @sl-change=${(event: Event) => {
                                  this.serverUrl = (
                                    event.target as HTMLSelectElement
                                  ).value;
                                }}
                              >
                                <sl-option value=${entry.url}
                                  >Default</sl-option
                                >
                                ${Object.entries(
                                  entry.endpoint_options || {}
                                ).map(
                                  ([label, url]) =>
                                    html`<sl-option value=${url}
                                      >${label}</sl-option
                                    >`
                                )}
                              </sl-select>`
                            : ''
                        }
                        ${this._renderCredential()}
                        <sl-details class="advanced" summary="Advanced"
                          >${this._renderFields()}</sl-details
                        >
                      `
                    : this._renderFields()
                }`
        }
        ${
          !choosing &&
          !this.onlyMe &&
          !this.server?.only_me &&
          this.connectionMode === 'shared' &&
          this.authType !== 'none'
            ? html`<p class="help-text">
                Shared with everyone in
                ${this.server?.owner_name || this.accountName}. Members with
                access use this server’s saved connection.
              </p>`
            : ''
        }
        ${
          this.errorMessage
            ? html`<p class="error" role="alert">
                ${withGuideLink(this.errorMessage)}
              </p>`
            : ''
        }
        <p class="help-text" role="status" ?hidden=${!this.saveWaiting}>
          ${this.saveWaiting ? 'Checking the server. It is saved when the check ends.' : ''}
        </p>
        ${
          // Sharing and tags of an existing server, where the deployment
          // reports the capability; nothing otherwise.
          this.server?.id && !this.server.only_me
            ? html`<capability-extension
                name="resource-access"
                style="display: contents;"
                .context=${{
                  kind: 'mcp_server',
                  resourceId: this.server.id,
                  sharedFrom: this.server.is_shared
                    ? (this.server.owner_name ?? 'parent account')
                    : undefined,
                  readOnly: this.server.read_only || this.server.is_shared,
                }}
              ></capability-extension>`
            : ''
        }

        <div slot="footer">
          <sl-button @click=${() => this.closeModal()}>Cancel</sl-button>
          ${
            choosing
              ? ''
              : html`<sl-button
                  variant="primary"
                  @click=${() => this.handleSave()}
                  ?disabled=${this.unverifiedSave}
                  .loading=${this.isLoading || this.oauthConnecting || this.probing}
                >
                  ${this.server ? 'Save' : this.authType === 'oauth' ? 'Continue to sign-in' : 'Add'}
                </sl-button>`
          }
        </div>
      </sl-dialog>
    `;
  }

  /** Name, URL, prefix and authentication: the whole form. */
  private _renderFields() {
    return html`
      <sl-input
        label="Server Name"
        name="name"
        .value=${this.serverName}
        @sl-input=${(e: any) => (this.serverName = e.target.value)}
        required
        placeholder="e.g., My MCP Server"
      ></sl-input>

      <sl-input
        label="Server URL"
        name="url"
        .value=${this.serverUrl}
        @sl-input=${(e: any) => {
          this.serverUrl = e.target.value;
          this.authProbeGeneration++;
          this.probing = false;
          if (!this.server && !this._catalogEntry && !this.manuallySelectedAuth)
            this.authType = 'none';
        }}
        @sl-change=${() => {
          if (!this.server && !this.serverName.trim())
            this.serverName = serverNameFrom(this.serverUrl);
          this.authProbe = this._probeAuth();
        }}
        required
        placeholder="https://mcp.example.com/mcp"
      ></sl-input>
      <div class="help-text">Streamable HTTP servers only.</div>

      ${
        this.server?.warnings?.length
          ? html`<div
              class="warnings"
              role="note"
              data-testid="mcp-server-warnings"
            >
              <strong>Tool name collisions</strong>
              ${this.server.warnings.map(
                (warning: string) => html`<div>${warning}</div>`
              )}
            </div>`
          : ''
      }

      <sl-input
        label="Tool prefix (optional)"
        name="tool_prefix"
        .value=${this.toolPrefix}
        @sl-input=${(e: any) => (this.toolPrefix = e.target.value)}
        placeholder="e.g., crm"
        maxlength="32"
      ></sl-input>
      <div class="help-text prefix-preview" data-testid="prefix-preview">
        ${this._prefixPreview()}
      </div>

      <sl-select
        label="How to connect"
        name="auth_type"
        .value=${this.authType}
        @sl-change=${(e: any) => {
          this.manuallySelectedAuth = true;
          this.probing = false;
          this.bearerToken = '';
          this.oauthClientSecret = '';
          this.authType = e.target.value;
        }}
      >
        <sl-option value="none">None</sl-option>
        <sl-option value="bearer">API key or token</sl-option>
        <sl-option value="api_key">API key header</sl-option>
        <sl-option value="oauth">Sign in with the provider (OAuth)</sl-option>
      </sl-select>
      ${this.guidedConnection ? '' : this._renderCredential()}
      ${
        this.authType === 'oauth'
          ? html`
              ${
                this.guidedConnection
                  ? this._oauthFields()
                  : html` <sl-details class="advanced" summary="Advanced"
                      >${this._oauthFields()}</sl-details
                    >`
              }
              ${
                this.server
                  ? html`<p role="status">
                      ${this.connectionMode === 'per_member' ? 'Discovery · ' : ''}${this.oauthConnecting ? 'Connecting…' : incompleteSignIn(this.server) || ({ disconnected: 'Disconnected', connecting: 'Connecting…', connected: 'Connected', reconnect_required: 'Reconnect required' } as Record<string, string>)[this.server?.connection_state || 'disconnected']}
                    </p>`
                  : ''
              }
              ${
                this.server?.connection_state === 'connected' &&
                (this.connectionMode !== 'per_member' ||
                  this.canManageDiscovery)
                  ? html`
                      <sl-button
                        variant="primary"
                        outline
                        ?disabled=${this.oauthConnecting || this.unverifiedSave}
                        @click=${() => this.handleSave(true)}
                      >
                        <sl-icon
                          slot="prefix"
                          name="box-arrow-up-right"
                        ></sl-icon>
                        ${this.connectionMode === 'per_member' ? 'Reconnect discovery' : 'Reconnect account'}
                      </sl-button>
                    `
                  : ''
              }
            `
          : ''
      }
    `;
  }

  /** The guided sign-in step keeps all its optional OAuth settings together. */
  protected moreOptions(
    fields: TemplateResult | typeof nothing = nothing,
    allowHeader = true
  ): TemplateResult | typeof nothing {
    const showHeader =
      allowHeader &&
      this.headerSupported &&
      this.connectionMode === 'per_member' &&
      this.authType === 'oauth' &&
      this.canManageDiscovery &&
      !this.server?.read_only &&
      !this.server?.is_shared;
    if (!showHeader && fields === nothing) return nothing;
    const saved = this.server?.agent_key_header?.trim().toLowerCase();
    return html`<sl-details
      class="more-options"
      summary="More options"
      ?open=${showHeader && !!saved && saved !== 'authorization'}
    >
      ${
        showHeader
          ? html`<sl-input
              label="Header for agents' own API keys"
              name="agent_key_header"
              maxlength="128"
              placeholder="Authorization"
              help-text="Only agents that use their own API key need this setting. Members who sign in are unaffected. Leave Authorization unless the provider’s documentation names another header, such as X-API-Key."
              .value=${this.agentKeyHeader}
              @sl-input=${(e: Event) => (this.agentKeyHeader = (e.target as SlInput).value)}
            ></sl-input>`
          : nothing
      }
      ${fields}
    </sl-details>`;
  }

  protected _oauthFields() {
    return html`
      <sl-input
        label="Client ID (optional)"
        .value=${this.oauthClientId}
        @sl-input=${(e: any) => (this.oauthClientId = e.target.value)}
        help-text="Leave empty to register automatically, if the server supports it."
      ></sl-input>
      <sl-input
        label="Client secret (optional)"
        type="password"
        .value=${this.oauthClientSecret}
        @sl-input=${(e: any) => (this.oauthClientSecret = e.target.value)}
        help-text=${
          this.server
            ? 'Leave empty to keep the saved one.'
            : 'Not needed for public clients.'
        }
      ></sl-input>
      <sl-input
        label="Authorization server issuer (optional)"
        .value=${this.oauthIssuer}
        @sl-input=${(e: any) => (this.oauthIssuer = e.target.value)}
        help-text="Only needed when the server lists several."
      ></sl-input>
      <sl-input
        label="Scopes (optional)"
        .value=${this.oauthScope}
        @sl-input=${(e: any) => (this.oauthScope = e.target.value)}
      ></sl-input>
    `;
  }

  protected _renderCredential() {
    const entry = this._catalogEntry;
    if (['bearer', 'api_key'].includes(this.authType)) {
      return html`<sl-input
          label="API key or token"
          name="bearer_token"
          type="password"
          password-toggle
          autocomplete="off"
          .value=${this.bearerToken}
          @sl-input=${(e: Event) => (this.bearerToken = (e.target as SlInput).value)}
          help-text=${entry?.auth_note || 'Paste the key provided by this server.'}
        >
        </sl-input>
        ${entry?.bearer_auth_note ? html`<p class="help-text" data-testid="bearer-auth-note">${entry.bearer_auth_note}</p>` : ''}`;
    }
    if (
      this.authType === 'oauth' &&
      this.server?.status !== 'disabled' &&
      this.server?.connection_state !== 'connected'
    ) {
      if (
        this.server?.connection_mode === 'per_member' &&
        this.connectionMode === 'per_member' &&
        this.headerSupported
      )
        return html`<p class="catalog-connect">
          Changing only the agent key header keeps existing sign-ins. Other
          provider changes may require signing in again.
        </p>`;
      return html`<p
        class="catalog-connect"
        data-testid=${entry ? 'catalog-connect' : 'oauth-sign-in-note'}
      >
        ${this.server ? "Saving opens the provider's sign-in page." : `Continue opens ${entry?.name || 'the provider'}'s sign-in page.`}
      </p>`;
    }
    return '';
  }

  /** A person who may only ask reads other words around the same list. */
  protected get catalogWords() {
    return {
      custom: 'Custom server',
      customNote: 'Connect using an MCP URL.',
      unavailable:
        'The catalog is unavailable. You can still add a custom server.',
    };
  }

  /** Keep all catalog facts available on the selected server, including samples. */
  protected _catalogDetails(entry: api.CatalogServer, link = 'Setup guide') {
    const tools = entry.tools ?? [];
    const line = (label: string, access: 'read' | 'change') => {
      const names = tools
        .filter((tool) => tool.access === access)
        .map((tool) => tool.name);
      return names.length
        ? html`<small data-access=${access}
            >${label} <span class="tool-names">${names.join(', ')}</span></small
          >`
        : nothing;
    };
    return html`<div class="catalog-facts">
      <p class="catalog-note">
        ${entry.description}
        <a href=${entry.docs_url} target="_blank" rel="noopener noreferrer"
          >${link}</a
        >
      </p>
      <small
        >${entry.publisher ? `Run by ${entry.publisher} · ` : ''}${signInWords(entry.auth_type)}</small
      >
      ${entry.sample ? html`<small>Sample · A public server to try things with. ${entry.publisher || 'A third party'} operates this server independently of Preloop.</small>` : nothing}
      ${line('Reads', 'read')}${line('Can change', 'change')}
      ${tools.length ? html`<small>Main tools${entry.tools_as_of ? ` as of ${catalogDate(entry.tools_as_of)}` : ''}</small>` : nothing}
    </div>`;
  }

  protected _renderCatalog() {
    const search = this._search.trim().toLowerCase();
    const found = this._catalog.filter((entry) =>
      matchesCatalog(entry, search)
    );
    const matches = found.filter(
      (entry) => !this._category || entry.category === this._category
    );
    const categories = Object.keys(CATALOG_CATEGORIES).filter((id) =>
      this._catalog.some((entry) => entry.category === id)
    );
    const connected = this.existingServers.filter(
      (server) => !server.is_shared && isConnected(server)
    );
    const connectedMatches = connected.filter((server) => {
      const entry = this._catalog.find((item) => item.url === server.url);
      return (
        server.name.toLowerCase().includes(search) ||
        (entry && matchesCatalog(entry, search))
      );
    });
    const customLink = html`<button
      type="button"
      class="link"
      data-testid="no-match-custom"
      @click=${() => this._pickCatalog(null)}
    >
      ${this.catalogWords.custom}
    </button>`;
    return html`<section class="catalog" data-testid="mcp-catalog">
      <div class="catalog-actions">
        <button
          type="button"
          class="catalog-card"
          data-catalog-id="custom"
          @click=${() => this._pickCatalog(null)}
        >
          <strong
            ><span class="initial" aria-hidden="true">+</span
            >${this.catalogWords.custom}</strong
          >
          <small>${this.catalogWords.customNote}</small>
        </button>
        ${
          this.offersRestApi
            ? html`<button
                type="button"
                class="catalog-card"
                data-catalog-id="rest-api"
                @click=${() => (this.addingRestApi = true)}
              >
                <strong
                  ><span class="initial" aria-hidden="true">{}</span>REST
                  API</strong
                >
                <small>Use OpenAPI or enter operations by hand.</small>
              </button>`
            : ''
        }
      </div>
      <sl-input
        name="catalog_search"
        label="Find a server"
        type="search"
        clearable
        placeholder="Search by name or purpose"
        .value=${this._search}
        @sl-input=${(e: Event) => (this._search = (e.target as SlInput).value)}
      >
        <sl-icon slot="prefix" name="search"></sl-icon>
      </sl-input>
      <sl-tab-group>
        <sl-tab slot="nav" panel="all">All</sl-tab>
        <sl-tab slot="nav" panel="connected"
          >Connected${this.connectionsNotice ? '' : ` (${connected.length})`}</sl-tab
        >
        <sl-tab-panel name="all">
          ${
            categories.length > 1
              ? html`<div class="categories" role="group" aria-label="Category">
                  ${['', ...categories].map(
                    (id) =>
                      html`<button
                        type="button"
                        data-category=${id || 'all'}
                        aria-pressed=${this._category === id ? 'true' : 'false'}
                        @click=${() => (this._category = id)}
                      >
                        ${CATALOG_CATEGORIES[id] ?? 'Everything'}
                      </button>`
                  )}
                </div>`
              : ''
          }
          ${
            !matches.length
              ? html`<p role="status">
                  ${
                    !this._catalogLoaded
                      ? 'Loading servers…'
                      : !this._catalog.length
                        ? this.catalogWords.unavailable
                        : found.length
                          ? html`No match in
                              ${CATALOG_CATEGORIES[this._category]}.
                              <button
                                type="button"
                                class="link"
                                @click=${() => (this._category = '')}
                              >
                                Show ${found.length} in other categories
                              </button>`
                          : html`No server here matches
                            “${this._search.trim()}”. `
                  }
                  ${this._catalogLoaded ? customLink : nothing}
                </p>`
              : ''
          }
          <div class="catalog-choices compact">
            ${matches.map(
              (item) =>
                html`<button
                  class="catalog-card"
                  type="button"
                  aria-description=${item.description}
                  data-catalog-id=${item.id}
                  @click=${() => this._pickCatalog(item)}
                >
                  ${serverLogo(item.id, item.name[0])}
                  <strong
                    >${item.name}${item.sample ? html` <sl-badge class="sample" pill variant="neutral">Sample</sl-badge>` : ''}</strong
                  >
                </button>`
            )}
          </div>
        </sl-tab-panel>
        <sl-tab-panel name="connected">
          ${
            connectedMatches.length
              ? html`<div class="catalog-choices">
                  ${connectedMatches.map(
                    (server) =>
                      html`<a
                        class="catalog-card"
                        href=${serverLocation(server.id)}
                        @click=${(event: MouseEvent) => {
                          if (
                            !event.metaKey &&
                            !event.ctrlKey &&
                            !event.shiftKey &&
                            !event.altKey
                          )
                            this.closeModal();
                        }}
                      >
                        ${serverLogo(catalogIdForUrl(server.url), server.name.charAt(0).toUpperCase())}
                        <strong>${server.name}</strong>
                        <small
                          >${server.connection_mode === 'per_member' ? 'Connected' : 'Active'}${server.tool_count == null ? '' : ` · ${server.tool_count} ${server.tool_count === 1 ? 'tool' : 'tools'}`}</small
                        >
                      </a>`
                  )}
                </div>`
              : html`<p role="status">
                  ${this.connectionsNotice || (connected.length ? 'No matching connections.' : 'No servers connected yet.')}
                  ${search && !this.connectionsNotice ? customLink : nothing}
                </p>`
          }
        </sl-tab-panel>
      </sl-tab-group>
    </section>`;
  }

  protected _showCatalog() {
    ++this.generation;
    this.agentKeyHeader = 'Authorization';
    this.bearerToken = this.oauthClientSecret = '';
    this._catalogEntry = null;
    this.addingRestApi = false;
    this._choosing = true;
    this.errorMessage = '';
    this.updateComplete.then(() =>
      this.shadowRoot
        ?.querySelector<SlInput>('[name="catalog_search"]')
        ?.focus()
    );
  }

  private async _probeAuth() {
    const url = this.serverUrl.trim();
    if (
      this.server ||
      this._catalogEntry ||
      this.manuallySelectedAuth ||
      !/^https?:\/\//i.test(url)
    )
      return;
    const generation = ++this.authProbeGeneration;
    this.probing = true;
    try {
      const oauth = await this._api.probeMcpOAuth(url);
      if (generation === this.authProbeGeneration && !this.manuallySelectedAuth)
        this.authType = oauth ? 'oauth' : 'none';
    } catch {
      // Manual selection stays available when discovery is unavailable.
    } finally {
      if (generation === this.authProbeGeneration) this.probing = false;
    }
  }

  protected _pickCatalog(entry: api.CatalogServer | null) {
    this._choosing = false;
    this.onlyMe = false;
    this.manuallySelectedAuth = false;
    this.authProbeGeneration++;
    this.probing = false;
    this._catalogEntry = entry;
    this.serverName = entry?.name || '';
    this.serverUrl = entry?.url || '';
    this.transport = entry?.transport || 'http-streaming';
    this.authType = entry?.auth_type || 'none';
    this.agentKeyHeader = 'Authorization';
    this.toolPrefix = entry?.suggested_prefix || '';
    if (entry) {
      const usedNames = new Set(
        this.existingServers.map((server) => server.name.toLowerCase())
      );
      const usedPrefixes = new Set(
        this.existingServers.map((server) => server.tool_prefix)
      );
      if (
        usedNames.has(entry.name.toLowerCase()) ||
        this.existingServers.some(
          (server) =>
            server.url === entry.url ||
            Object.values(entry.endpoint_options || {}).includes(server.url)
        ) ||
        (this.toolPrefix && usedPrefixes.has(this.toolPrefix))
      ) {
        let suffix = 2;
        do {
          this.serverName = `${entry.name} ${suffix}`;
          this.toolPrefix = `${entry.suggested_prefix || entry.id}_${suffix}`;
          suffix++;
        } while (
          usedNames.has(this.serverName.toLowerCase()) ||
          usedPrefixes.has(this.toolPrefix)
        );
      }
    }
    this.bearerToken = '';
    this.oauthClientId = '';
    this.oauthClientSecret = '';
    this.oauthIssuer = '';
    this.oauthScope = '';
    this.errorMessage = '';
    this.updateComplete.then(() => {
      const field = entry
        ? this.authType === 'bearer'
          ? '[name="bearer_token"]'
          : '[slot="footer"] [variant="primary"]'
        : '[name="name"]';
      this.shadowRoot?.querySelector<HTMLElement>(field)?.focus();
    });
  }

  /** What the prefix does to tool names, live, with an example. */
  protected _prefixPreview() {
    const prefix = normalizeToolPrefix(this.toolPrefix);
    const example: string | undefined =
      this._catalogEntry?.starter_rules?.[0]?.tool ||
      this._catalogEntry?.tools?.[0]?.name ||
      this.server?.tools?.[0]?.name;
    if (!prefix) {
      return (
        this._catalogEntry?.prefix_note ||
        'Only needed when another server has the same tool names.'
      );
    }
    // Without a known tool there is nothing true to show as an example.
    if (!example)
      return html`Every tool name starts with <code>${prefix}_</code>.`;
    return html`Agents see <code>${prefix}_${example}</code>.
      ${
        example.startsWith(`${prefix}_`)
          ? html`The tool names already start with <code>${prefix}_</code>.`
          : ''
      }
      ${this.server ? 'Changing it renames the tools agents see.' : ''}`;
  }

  /** Guided hosts verify the saved identity in place, including scan failures. */
  protected saveReviewed?: (
    payload: Record<string, unknown>,
    current: () => boolean,
    matches: (saved: Partial<MCPServer>) => boolean,
    startOAuth: boolean
  ) => Promise<void>;
  private modeSnapshot(impact: ModeChange): string {
    // The roster has no guaranteed database order. Compare every displayed
    // fact and caller identity, retaining duplicate names and counts.
    const { grants, assignments, pending, callers } = impact;
    const rows = callers
      .map(({ kind, principal_id, name, state }) =>
        JSON.stringify([kind, principal_id, name, state])
      )
      .sort();
    return JSON.stringify([grants, assignments, pending, rows]);
  }

  private async confirmModeChange(
    serverId: string,
    switching: boolean,
    current: () => boolean
  ): Promise<string | null> {
    const reviewed = await connectionImpact(
      serverId,
      current,
      this._api.fetchWithAuth
    );
    if (!current()) return null;
    const { callers, review } = reviewed;
    const shared = this.connectionMode === 'shared';
    const content = document.createElement('div');
    render(
      html`
        <p>
          ${switching ? 'Switching modes' : 'Changing these settings'} deletes
          ${connectionCounts(reviewed)}.
        </p>
        ${
          switching && shared && this.authType === 'oauth'
            ? html`<p>
                Connections change only after a successful administrator
                sign-in. Other edits are saved before sign-in.
              </p>`
            : nothing
        }
        <strong>Affected callers (${callers.length})</strong>
        <ul
          style="max-height:35vh;overflow:auto;overflow-wrap:anywhere;padding-left:1.2rem"
        >
          ${callers.map((c) => {
            const machine = c.kind === 'agent' || c.kind === 'key';
            const effect = !switching
              ? 'Must reconnect or be assigned again'
              : shared
                ? c.state === 'connected'
                  ? 'Switches to shared'
                  : 'Gains shared access'
                : machine
                  ? 'Blocked until connected or assigned'
                  : 'Blocked until member signs in';
            return html`<li>
              ${c.kind === 'key' ? 'API key' : c.kind} · ${c.name} — ${effect}
              ${machine ? html`<a style="color:var(--sl-color-primary-600)" href=${setupLink(c.kind, c.principal_id, serverId)} target="_blank" rel="noopener">${shared ? 'Review connection' : 'Set up connection'}</a>` : ''}
            </li>`;
          })}
        </ul>
        <small
          >Tool rules and provider permissions still apply.
          ${shared ? '' : 'Set up individual connections after applying this change.'}</small
        >
      `,
      content
    );
    const accepted = await confirmDialog({
      title: switching
        ? 'Change connection mode?'
        : 'Reset individual connections?',
      message: !switching
        ? 'Changing the provider settings removes individual access, including dedicated keys.'
        : shared
          ? 'Everyone with access to ' +
            this.serverName +
            ' will use the shared credential. This can increase their permissions.'
          : 'The shared credential for ' +
            this.serverName +
            ' will only be used for discovery.',
      content,
      variant: 'danger',
      confirmLabel: 'Apply changes',
    });
    if (
      !accepted ||
      !current() ||
      !this.opened ||
      !this.canManageDiscovery ||
      this.server?.id !== serverId
    )
      return null;
    const verified = await connectionImpact(
      serverId,
      current,
      this._api.fetchWithAuth
    );
    if (
      !current() ||
      verified.review !== review ||
      this.modeSnapshot(verified) !== this.modeSnapshot(reviewed)
    )
      throw new Error('Affected callers changed. Review the connection again.');
    return review;
  }

  async handleSave(connect = false) {
    if (
      this.unverifiedSave ||
      this.isLoading ||
      this.oauthConnecting ||
      this.saveWaiting
    )
      return;
    if (this.probing) {
      // The press that left the address field also started the check. Save
      // with its answer instead of dropping the press.
      const { generation } = this;
      this.errorMessage = '';
      this.saveWaiting = true;
      await this.authProbe;
      this.saveWaiting = false;
      if (generation !== this.generation || this.probing || !this.isConnected)
        return;
    }
    if (
      !this.canManageDiscovery &&
      (this.connectionMode === 'per_member' ||
        this.server?.connection_mode === 'per_member')
    ) {
      this.errorMessage =
        'An account administrator must configure individual sign-in.';
      return;
    }
    if (!this.active()) {
      this.errorMessage = 'Connection settings changed. Reopen this form.';
      return;
    }
    const generation = this.generation;
    const target = this.server;
    const draft = () =>
      JSON.stringify([
        this.connectionMode,
        this.authType,
        this.serverName,
        this.serverUrl,
        this.transport,
        this.agentKeyHeader,
        this.toolPrefix,
        this.bearerToken,
        this.oauthClientId,
        this.oauthClientSecret,
        this.oauthIssuer,
        this.oauthScope,
      ]);
    const original = draft();
    const current = () =>
      this.active() &&
      this.generation === generation &&
      this.server === target &&
      original === draft();
    const connectRequested = connect === true;
    this.isLoading = true;
    this.errorMessage = '';

    // Validate required fields
    if (!this.serverName.trim()) {
      this.errorMessage = 'Server name is required';
      this.isLoading = false;
      return;
    }

    if (!this.serverUrl.trim()) {
      this.errorMessage = 'Server URL is required';
      this.isLoading = false;
      return;
    }

    if (
      ['bearer', 'api_key'].includes(this.authType) &&
      !this.bearerToken.trim() &&
      !(this.saveReviewed && this.server?.auth_type === this.authType)
    ) {
      this.errorMessage =
        'Paste an API key or token from the provider to connect.';
      this.isLoading = false;
      return;
    }

    const prefix = normalizeToolPrefix(this.toolPrefix);
    if (prefix && !/^[a-z0-9_]{1,32}$/.test(prefix)) {
      this.errorMessage =
        'Tool prefix must be lowercase letters, digits and underscores, at most 32 characters';
      this.isLoading = false;
      return;
    }

    // Build auth config
    let authConfigObj = null;
    if (
      ['bearer', 'api_key'].includes(this.authType) &&
      this.bearerToken.trim()
    ) {
      // auth_config replaces the stored object: keep the settings this form
      // does not edit (grant introspection, scope approval, identity headers).
      // Redacted secrets are sent back as the marker, which keeps them stored.
      const saved =
        this.server?.auth_type === this.authType
          ? this.server.auth_config || {}
          : {};
      authConfigObj = {
        ...saved,
        [this.authType === 'api_key' ? 'api_key' : 'token']: this.bearerToken,
      };
    } else if (this.authType === 'oauth') {
      const saved =
        this.server?.auth_type === 'oauth' ? this.server.auth_config || {} : {};
      authConfigObj = { ...saved };
      const clientId = this.oauthClientId.trim();
      if (clientId !== (saved.client_id || '')) {
        if (clientId) authConfigObj.client_id = clientId;
        else delete authConfigObj.client_id;
      }
      const issuer = this.oauthIssuer.trim();
      if (issuer !== (saved.issuer || '')) {
        if (issuer) authConfigObj.issuer = issuer;
        else delete authConfigObj.issuer;
      }
      // Preserve optional fields and the stored scope representation when only
      // other form fields changed; changing consent bindings invalidates grants.
      const savedScope = saved.scope ?? saved.scopes ?? '';
      const originalScope = Array.isArray(savedScope)
        ? savedScope.join(' ')
        : savedScope;
      if (this.oauthScope.trim() !== originalScope.trim()) {
        authConfigObj.scope = this.oauthScope.trim();
        delete authConfigObj.scopes;
      }
      if (this.oauthClientSecret)
        authConfigObj.client_secret = this.oauthClientSecret;
    }

    const candidate = this.agentKeyHeader.trim();
    const header =
      !candidate || candidate.toLowerCase() === 'authorization'
        ? 'Authorization'
        : candidate;
    const individualOAuth =
      this.connectionMode === 'per_member' && this.authType === 'oauth';
    const headerChanged =
      individualOAuth &&
      header !== (target?.agent_key_header || 'Authorization');
    const headerSupported = this.headerSupported;
    if (headerChanged && !headerSupported) {
      this.errorMessage =
        'Update the server before changing the agent key header.';
      this.isLoading = false;
      return;
    }
    const serverData = {
      ...(target?.grant_revision
        ? { expected_grant_revision: target.grant_revision }
        : {}),
      name: this.serverName,
      url: this.serverUrl,
      transport: this.transport,
      ...(!target && this.onlyMe ? { only_me: true } : {}),
      connection_mode: this.connectionMode,
      ...(individualOAuth && headerSupported
        ? { agent_key_header: header }
        : {}),
      auth_type: this.authType,
      auth_config: authConfigObj,
      ...(this.server?.status === 'error' ? { status: 'active' } : {}),
      tool_prefix: prefix || null,
    };

    const urlChanged = target && target.url !== serverData.url;
    const transportChanged =
      target && (target.transport || 'http-streaming') !== serverData.transport;
    const destinationChanged =
      target &&
      (target.auth_type !== serverData.auth_type ||
        urlChanged ||
        transportChanged);
    const configChanged =
      target &&
      ['issuer', 'client_id', 'scope', 'scopes', 'key_name'].some(
        (key) =>
          JSON.stringify(target.auth_config?.[key]) !==
          JSON.stringify(authConfigObj?.[key])
      );

    const settingsMatch = (saved: Partial<MCPServer> | undefined) => {
      // Compare the submitted mode. A switch to shared OAuth is deferred
      // until sign-in, so that edit alone does not rotate the revision.
      const rotates =
        headerChanged ||
        destinationChanged ||
        (authConfigObj !== null && configChanged) ||
        (target?.connection_mode || 'shared') !== serverData.connection_mode;
      const confirmed =
        !!saved?.id &&
        (!this.onlyMe || saved.only_me === true) &&
        (!target || saved.id === target.id) &&
        !saved.read_only &&
        !saved.is_shared &&
        (!target?.grant_revision ||
          (!!saved.grant_revision &&
            (!rotates || saved.grant_revision !== target.grant_revision) &&
            (!urlChanged || saved.url === serverData.url) &&
            (!transportChanged || saved.transport === serverData.transport))) &&
        ((!target?.grant_revision && saved.auth_type === undefined) ||
          saved.auth_type === serverData.auth_type) &&
        ((!target?.grant_revision && saved.connection_mode === undefined) ||
          saved.connection_mode === serverData.connection_mode) &&
        (!serverData.agent_key_header ||
          (saved.auth_type === serverData.auth_type &&
            saved.connection_mode === serverData.connection_mode &&
            saved.agent_key_header === header &&
            !!saved.grant_revision));
      // A successful write can return an incompatible receipt. Never submit it twice.
      if (!confirmed) this.unverifiedSave = true;
      return confirmed;
    };
    let reviewing = false;
    let switchWithOAuth = false;
    let startOAuth = true;
    try {
      if (this.server) {
        const server = this.server;
        const switching =
          (server.connection_mode || 'shared') !== this.connectionMode;
        const reset =
          server.connection_mode === 'per_member' &&
          (server.status === 'disabled' ||
            destinationChanged ||
            configChanged ||
            JSON.stringify(server.auth_config?.client_secret) !==
              JSON.stringify(authConfigObj?.client_secret));
        switchWithOAuth =
          this.server.connection_mode === 'per_member' &&
          this.connectionMode === 'shared' &&
          this.authType === 'oauth';
        if (
          (switching || server.connection_mode === 'per_member') &&
          !server.grant_revision
        )
          throw new api.ConnectionReviewUnavailable();
        if (switchWithOAuth && reset) {
          this.errorMessage =
            'Review and save the provider changes in individual mode first. They remove individual connections even if you cancel shared sign-in.';
          return;
        }
        if (switching || reset) {
          reviewing = true;
          const review = await this.confirmModeChange(
            server.id,
            switching,
            current
          );
          if (!review) return;
          if (!current()) {
            this.errorMessage =
              'Connection settings changed. Review them again.';
            return;
          }
          Object.assign(serverData, { expected_connection_review: review });
          reviewing = false;
        }
        if (switchWithOAuth) serverData.connection_mode = 'per_member';
        startOAuth = reset || switching || !headerChanged;
      }
      if (this.saveReviewed) {
        if (
          this.server &&
          !this.bearerToken.trim() &&
          ['api_key', 'bearer'].includes(this.authType)
        )
          serverData.auth_config = { redacted: true };
        await this.saveReviewed(serverData, current, settingsMatch, startOAuth);
        return;
      }
      if (this.server) {
        const server = this.server;
        const updatedServer = await this._api.updateMCPServer(
          server.id,
          serverData,
          current
        );
        if (!current()) return;
        if (!settingsMatch(updatedServer))
          throw new Error('Check the saved settings.');
        // If editing an OAuth server, redirect immediately (keep modal open)
        if (
          this.authType === 'oauth' &&
          updatedServer.status !== 'disabled' &&
          (switchWithOAuth ||
            connectRequested ||
            (startOAuth && updatedServer.connection_state !== 'connected'))
        ) {
          if (switchWithOAuth)
            await this._startOAuthFlow(updatedServer.id, true);
          else await this._startOAuthFlow(updatedServer.id);
          return;
        }
        this.dispatchEvent(
          new CustomEvent('server-updated', {
            detail: { server: updatedServer },
          })
        );
      } else {
        const newServer = await this._api.createMCPServer(serverData, current);
        if (!current()) return;
        if (!settingsMatch(newServer))
          throw new Error('Check the saved settings.');
        // For new OAuth servers, redirect immediately (keep modal open). The
        // inventory is available on return, when Tools can offer an access choice.
        if (this.authType === 'oauth') {
          rememberRuleSuggestions(newServer.id);
          this.editingId = newServer.id;
          this.editingRevision = newServer.grant_revision;
          this.server = newServer;
          await this._startOAuthFlow(newServer.id);
          return;
        }
        this.dispatchEvent(
          new CustomEvent('server-added', { detail: { server: newServer } })
        );
      }
      this.closeModal(true);
    } catch (error) {
      if (current()) {
        this.oauthClientSecret = this.bearerToken = '';
        const unavailable = error instanceof api.ConnectionReviewUnavailable;
        if (unavailable) this.unverifiedSave = true;
        this.errorMessage =
          error instanceof api.InternalAddressError
            ? error.message
            : unavailable
              ? 'Server settings changed or review is unavailable. Refresh and reopen this server in the updated console. Check the header and affected callers before saving.'
              : reviewing
                ? 'Unable to check affected callers. Refresh before making changes.'
                : 'Could not verify the saved server. Refresh and check its settings before trying again.';
      }
    } finally {
      this.isLoading = false;
    }
  }

  protected get authorizationTarget(): string | undefined {
    return this.server?.id;
  }

  protected async _startOAuthFlow(serverId?: string, switchShared = false) {
    const id = serverId || this.server?.id;
    if (!id || !this.active()) return;
    const generation = this.generation;
    const target = this.server;
    const current = () =>
      this.active() &&
      generation === this.generation &&
      this.server === target &&
      this.authorizationTarget === id &&
      this.authType === 'oauth';
    if (!current()) return;
    // Exchange the session for a short-lived, server-scoped authorize token so
    // the reusable access token never lands in the URL (browser history, server
    // logs, Referer). The browser then does a full-page redirect that the
    // backend 302s to the external consent form.
    this.oauthConnecting = true;
    try {
      const response = await this._api.fetchWithAuth(
        switchShared
          ? `${REST_API_PREFIX}/upstream-connections/${id}/shared-authorize-token`
          : `${REST_API_PREFIX}/mcp-servers/${id}/oauth/authorize-token`,
        {
          method: 'POST',
          noReplay: true,
          retryAuth: false,
          redirect: 'error',
          isCurrent: current,
        }
      );
      if (!current()) return;
      if (!response.ok) {
        this.oauthConnecting = false;
        this.errorMessage =
          'Preloop saved the server but could not open provider sign-in. Refresh and check its settings before trying again.';
        return;
      }
      const { authorize_token: authorizeToken } = await response.json();
      if (!current()) return;
      if (typeof authorizeToken !== 'string' || !authorizeToken)
        throw new Error('Missing authorization.');
      window.location.href = `${REST_API_PREFIX}/mcp-servers/${id}/oauth/authorize?code=${encodeURIComponent(
        authorizeToken
      )}`;
    } catch {
      if (!current()) return;
      this.oauthConnecting = false;
      this.errorMessage =
        'Preloop could not open provider sign-in. Refresh and check its settings before trying again.';
    }
  }

  closeModal(success = false) {
    ++this.generation;
    this.oauthClientSecret = this.bearerToken = '';
    if (typeof success !== 'boolean') {
      success = false;
    }
    const event = new CustomEvent('close-modal', {
      bubbles: true,
      composed: true,
      detail: { success },
    });
    this.dispatchEvent(event);
    this.opened = false;
  }
}
