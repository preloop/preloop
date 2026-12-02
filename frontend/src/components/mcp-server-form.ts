import { REST_API_PREFIX } from '../api-path';
import { LitElement, html, css } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import * as api from '../api';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/textarea/textarea.js';
import type SlInput from '@shoelace-style/shoelace/dist/components/input/input.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import './capability-extension';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import { rememberRuleSuggestions } from '../utils/pending-rule-suggestions';
import './server-rule-suggestions';
import type {
  SuggestionsDoneDetail,
  SuggestionsLoadedDetail,
} from './server-rule-suggestions';

/**
 * The tool names agents will see for a prefix, as the server stores it: the
 * separator is added for the user, so trailing underscores are dropped.
 */
export function normalizeToolPrefix(prefix: string): string {
  return prefix.trim().replace(/_+$/, '');
}

@customElement('mcp-server-form')
export class MCPServerForm extends LitElement {
  @property({ type: Object })
  server: any = null;

  /**
   * @internal
   */
  _api = api;

  @property({ type: Boolean })
  opened = true;

  @state()
  private serverName = '';

  @state()
  private serverUrl = '';

  @state()
  private transport = 'http-streaming';

  @state()
  private authType = 'none';

  @state()
  private bearerToken = '';

  @state()
  private toolPrefix = '';

  @state()
  private isLoading = false;

  @state()
  private errorMessage = '';

  @state() private oauthClientId = '';
  @state() private oauthClientSecret = '';
  @state() private oauthIssuer = '';
  @state() private oauthScope = '';
  @state() private oauthConnecting = false;

  /** Well-known servers that can be added in one click. */
  @state() private _catalog: api.CatalogServer[] = [];
  @state() private _catalogEntry: api.CatalogServer | null = null;
  /**
   * The server just added: the dialog then offers its suggested rules
   * before it closes.
   */
  @state() private _added: any = null;

  static styles = [
    consoleDialogStyles,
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
      .catalog {
        margin-bottom: 1rem;
      }
      .catalog-title {
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        margin: 0 0 0.5rem;
      }
      .catalog-choices {
        display: flex;
        flex-wrap: wrap;
        gap: 0.5rem;
      }
      .catalog-note {
        font-size: var(--console-text-body, 14px);
        margin: 0.75rem 0 0;
      }
      .catalog-connect {
        font-size: var(--console-text-body, 14px);
        margin: 0 0 1rem;
      }
      sl-details.advanced {
        margin-bottom: 1rem;
      }
      .catalog-note a {
        color: var(--console-link-color, var(--sl-color-primary-600));
      }
      .added {
        font-size: var(--console-text-body, 14px);
        margin: 0 0 1rem;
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
    if (!this.server) {
      void this._api
        .getMcpServerCatalog()
        .then(
          (catalog) => (this._catalog = Array.isArray(catalog) ? catalog : [])
        )
        .catch(() => (this._catalog = []));
    }
    if (this.server) {
      this.serverName = this.server.name;
      this.serverUrl = this.server.url;
      this.transport = this.server.transport || 'http-streaming';
      this.authType = this.server.auth_type || 'none';
      this.bearerToken = this.server.auth_config?.token || '';
      this.toolPrefix = this.server.tool_prefix || '';
      this.oauthClientId = this.server.auth_config?.client_id || '';
      this.oauthIssuer = this.server.auth_config?.issuer || '';
      const scope =
        this.server.auth_config?.scope ?? this.server.auth_config?.scopes ?? '';
      this.oauthScope = Array.isArray(scope) ? scope.join(' ') : scope;
    }
  }

  updated(changedProperties: Map<string, unknown>) {
    if (changedProperties.has('opened') && this.opened) {
      requestAnimationFrame(() => {
        const input = this.shadowRoot?.querySelector<SlInput>('sl-input');
        input?.focus();
      });
    }
  }

  render() {
    if (this._added) return this._renderSuggestionsStep();
    return html`
      <sl-dialog
        label="${this.server ? 'Edit' : 'Add'} MCP Server"
        ?open=${this.opened}
        @sl-request-close=${() => this.closeModal()}
      >
        ${this._renderCatalog()}
        ${
          this._catalogEntry && !this.server
            ? html`${this._renderCatalogConnect()}
                <sl-details class="advanced" summary="Advanced">
                  ${this._renderFields()}
                </sl-details>`
            : html`${this._renderFields()}`
        }
        ${
          this.errorMessage
            ? html`<p class="error" role="alert">${this.errorMessage}</p>`
            : ''
        }
        ${
          // Sharing and tags of an existing server, where the deployment
          // reports the capability; nothing otherwise.
          this.server?.id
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
          <sl-button
            variant="primary"
            @click=${() => this.handleSave()}
            .loading=${this.isLoading}
          >
            ${this.server ? 'Save' : 'Add'}
          </sl-button>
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
        @sl-input=${(e: any) => (this.serverUrl = e.target.value)}
        required
        placeholder="e.g., http://localhost:8001"
      ></sl-input>
      <div class="help-text">
        The base URL of your MCP server. Servers that use the Streamable HTTP
        transport are supported.
      </div>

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
        label="Authentication Type"
        name="auth_type"
        .value=${this.authType}
        @sl-change=${(e: any) => (this.authType = e.target.value)}
      >
        <sl-option value="none">None</sl-option>
        <sl-option value="bearer"
          >${
            this._catalogEntry?.bearer_auth_note
              ? 'Bearer token (agent API key)'
              : 'Bearer Token'
          }</sl-option
        >
        <sl-option value="oauth">OAuth 2.0</sl-option>
      </sl-select>
      ${
        this._catalogEntry?.bearer_auth_note
          ? html`<p class="help-text">
              ${this._catalogEntry.bearer_auth_note}
              <a
                href=${this._catalogEntry.docs_url}
                target="_blank"
                rel="noopener noreferrer"
                >Authentication documentation</a
              >
            </p>`
          : ''
      }
      ${
        this.authType === 'bearer'
          ? html`
              <sl-input
                label="Bearer Token"
                name="bearer_token"
                type="password"
                .value=${this.bearerToken}
                @sl-input=${(e: any) => (this.bearerToken = e.target.value)}
                placeholder="Enter your bearer token"
                password-toggle
              ></sl-input>
              <div class="help-text">
                Enter the bearer token required to authenticate with this MCP
                server
              </div>
            `
          : ''
      }
      ${
        this.authType === 'oauth'
          ? html`
              <div class="help-text">
                OAuth credentials will be obtained automatically via the MCP
                standard discovery flow. After saving, click "Connect OAuth
                Account" to authorize.
              </div>
              <sl-input
                label="Client ID (optional)"
                .value=${this.oauthClientId}
                @sl-input=${(e: any) => (this.oauthClientId = e.target.value)}
                help-text="Leave empty to use public client registration when supported."
              ></sl-input>
              <sl-input
                label="Client secret (optional)"
                type="password"
                .value=${this.oauthClientSecret}
                @sl-input=${(e: any) => (this.oauthClientSecret = e.target.value)}
                help-text="Leave empty to keep a saved secret. Public clients do not need one."
              ></sl-input>
              <sl-input
                label="Authorization server issuer (optional)"
                .value=${this.oauthIssuer}
                @sl-input=${(e: any) => (this.oauthIssuer = e.target.value)}
                help-text="Required when the MCP server advertises several authorization servers."
              ></sl-input>
              <sl-input
                label="Scopes (optional)"
                .value=${this.oauthScope}
                @sl-input=${(e: any) => (this.oauthScope = e.target.value)}
              ></sl-input>
              ${
                this.server
                  ? html`<p role="status">
                      ${this.oauthConnecting ? 'Connecting…' : ({ disconnected: 'Disconnected', connecting: 'Connecting…', connected: 'Connected', reconnect_required: 'Reconnect required' } as Record<string, string>)[this.server?.connection_state || 'disconnected']}
                    </p>`
                  : ''
              }
              ${
                this.server
                  ? html`
                      <sl-button
                        variant="primary"
                        outline
                        ?disabled=${this.oauthConnecting}
                        @click=${() => this.handleSave(true)}
                      >
                        <sl-icon
                          slot="prefix"
                          name="box-arrow-up-right"
                        ></sl-icon>
                        Connect OAuth Account
                      </sl-button>
                    `
                  : ''
              }
            `
          : ''
      }
    `;
  }

  /** How to connect a catalog server: sign in, or paste a token. */
  private _renderCatalogConnect() {
    const entry = this._catalogEntry!;
    if (entry.auth_type === 'bearer') {
      return html`<sl-input
        label="Token"
        name="bearer_token"
        type="password"
        password-toggle
        .value=${this.bearerToken}
        @sl-input=${(e: any) => (this.bearerToken = e.target.value)}
        help-text=${entry.auth_note || 'Paste the access token for this server.'}
      ></sl-input>`;
    }
    if (entry.auth_type === 'oauth' && this.authType === 'oauth') {
      return html`<p class="catalog-connect" data-testid="catalog-connect">
        After you click Add, you sign in to ${entry.name} on its own page.
      </p>`;
    }
    return '';
  }

  /** A row of well-known servers; picking one fills in the form. */
  private _renderCatalog() {
    if (this.server || this._catalog.length === 0) return '';
    const entry = this._catalogEntry;
    return html`
      <div class="catalog" data-testid="mcp-catalog">
        <p class="catalog-title">Popular servers, or enter your own below</p>
        <div class="catalog-choices">
          ${this._catalog.map(
            (item) =>
              html`<sl-button
                size="small"
                pill
                variant=${entry?.id === item.id ? 'primary' : 'default'}
                data-catalog-id=${item.id}
                @click=${() => this._pickCatalog(item)}
                >${item.name}</sl-button
              >`
          )}
        </div>
        ${
          entry
            ? html`<p class="catalog-note">
                ${entry.description}
                <a href=${entry.docs_url} target="_blank" rel="noopener"
                  >${entry.name}'s setup page</a
                >
              </p>`
            : ''
        }
      </div>
    `;
  }

  private _pickCatalog(entry: api.CatalogServer) {
    this._catalogEntry = entry;
    this.serverName = entry.id;
    this.serverUrl = entry.url;
    this.transport = entry.transport;
    this.authType = entry.auth_type;
    this.toolPrefix = entry.suggested_prefix || '';
    this.errorMessage = '';
  }

  /** What the prefix does to tool names, live, with an example. */
  private _prefixPreview() {
    const typed = this.toolPrefix.trim();
    const prefix = normalizeToolPrefix(typed);
    const example =
      this._catalogEntry?.starter_rules[0]?.tool ||
      this.server?.tools?.[0]?.name ||
      'search';
    if (!prefix) {
      return html`Agents see the server's own tool names, such as
        <code>${example}</code>. Set a prefix only when another server has tools
        with the same names. ${this._catalogEntry?.prefix_note || ''}`;
    }
    return html`Agents will see <code>${prefix}_${example}</code>.
      ${
        typed !== prefix
          ? html`The underscore between the prefix and the tool name is added
            for you.`
          : ''
      }
      ${
        example.startsWith(`${prefix}_`)
          ? html`This server's tool names already start with
              <code>${prefix}_</code>; you may not need a prefix.`
          : ''
      }
      Changing it later renames the tools agents see.`;
  }

  /**
   * After the server is added: its suggested rules, in the same dialog.
   * With no tools yet, or nothing to suggest, the dialog closes as before.
   */
  private _renderSuggestionsStep() {
    const server = this._added;
    return html`
      <sl-dialog
        label="Add MCP Server"
        ?open=${this.opened}
        @sl-request-close=${(e: CustomEvent) => {
          // Closing here is "not now": the server is added either way.
          if (e.target === e.currentTarget) this._finishAdd([], null);
        }}
      >
        <p class="added" data-testid="server-added-note">
          ${server.name} was added.
        </p>
        <server-rule-suggestions
          server-id=${server.id}
          server-name=${server.name}
          skip-label="Not now"
          @suggestions-loaded=${(e: CustomEvent<SuggestionsLoadedDetail>) => {
            if (!e.detail.offered) {
              this._finishAdd([], e.detail.hasTools ? e.detail.message : null);
            }
          }}
          @suggestions-done=${(e: CustomEvent<SuggestionsDoneDetail>) =>
            this._finishAdd(e.detail.results, null)}
        ></server-rule-suggestions>
      </sl-dialog>
    `;
  }

  /** Tell the page the server was added (and what was saved), then close. */
  private _finishAdd(
    savedRules: api.SavedSuggestedRule[],
    suggestionNote: string | null
  ) {
    const server = this._added;
    if (!server) return;
    this._added = null;
    this.dispatchEvent(
      new CustomEvent('server-added', {
        detail: {
          server,
          catalogId: this._catalogEntry?.id || null,
          savedRules,
          suggestionNote,
        },
      })
    );
    this.closeModal(true);
  }

  async handleSave(connect = false) {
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

    if (this.authType === 'bearer' && !this.bearerToken.trim()) {
      this.errorMessage =
        'Bearer token is required when using bearer authentication';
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
    if (this.authType === 'bearer' && this.bearerToken.trim()) {
      // auth_config replaces the stored object: keep the settings this form
      // does not edit (grant introspection, scope approval, identity headers).
      // Redacted secrets are sent back as the marker, which keeps them stored.
      const saved =
        this.server?.auth_type === 'bearer'
          ? this.server.auth_config || {}
          : {};
      authConfigObj = { ...saved, token: this.bearerToken };
    } else if (this.authType === 'oauth') {
      const saved = this.server?.auth_config || {};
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

    const serverData = {
      name: this.serverName,
      url: this.serverUrl,
      transport: this.transport,
      auth_type: this.authType,
      auth_config: authConfigObj,
      status: 'active', // Always active when created/updated
      tool_prefix: prefix || null,
    };

    try {
      if (this.server) {
        const updatedServer = await this._api.updateMCPServer(
          this.server.id,
          serverData
        );
        // If editing an OAuth server, redirect immediately (keep modal open)
        if (
          this.authType === 'oauth' &&
          (connectRequested || updatedServer.connection_state !== 'connected')
        ) {
          this._startOAuthFlow(updatedServer.id);
          return;
        }
        this.dispatchEvent(
          new CustomEvent('server-updated', {
            detail: { server: updatedServer },
          })
        );
      } else {
        const newServer = await this._api.createMCPServer(serverData);
        // For new OAuth servers, redirect immediately (keep modal open). The
        // tools are known only after sign-in, so the suggested rules are
        // offered when the Tools page sees the server connected.
        if (this.authType === 'oauth') {
          rememberRuleSuggestions(newServer.id);
          this._startOAuthFlow(newServer.id);
          return;
        }
        // Offer the suggested rules in this dialog; it closes after.
        this._added = newServer;
        return;
      }
      this.closeModal(true);
    } catch (error: any) {
      this.errorMessage = error.message;
    } finally {
      this.isLoading = false;
    }
  }

  private async _startOAuthFlow(serverId?: string) {
    const id = serverId || this.server?.id;
    if (!id) return;
    // Exchange the session for a short-lived, server-scoped authorize token so
    // the reusable access token never lands in the URL (browser history, server
    // logs, Referer). The browser then does a full-page redirect that the
    // backend 302s to the external consent form.
    this.oauthConnecting = true;
    try {
      const response = await this._api.fetchWithAuth(
        `${REST_API_PREFIX}/mcp-servers/${id}/oauth/authorize-token`,
        { method: 'POST' }
      );
      if (!response.ok) {
        this.oauthConnecting = false;
        this.errorMessage = 'Could not start the OAuth flow. Please try again.';
        return;
      }
      const { authorize_token: authorizeToken } = await response.json();
      window.location.href = `${REST_API_PREFIX}/mcp-servers/${id}/oauth/authorize?code=${encodeURIComponent(
        authorizeToken
      )}`;
    } catch (error) {
      this.oauthConnecting = false;
      this.errorMessage =
        'Could not connect. Check your sign-in and try again.';
    }
  }

  closeModal(success = false) {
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
