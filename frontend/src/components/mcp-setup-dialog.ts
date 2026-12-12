import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import {
  createApiKey,
  listConnectedMcpClients,
  revokeMcpClient,
  type ConnectedMcpClient,
} from '../api';
import './tool-set-binding';
import { toolSetRequest, type ToolSet } from '../services/tool-sets';
import { confirmDialog } from './confirm-dialog';
import { consoleDialogStyles } from '../styles/console-dialog';
import { cliInstallCommand } from '../utils/cli-install';
import { randomUuid } from '../utils/random-uuid';
import { shellQuote } from '../utils/shell';
import {
  MCP_SETUP_CLIENTS,
  MCP_SIGN_IN_ATTRIBUTION,
  MCP_SIGN_IN_CREDENTIALS,
  cursorMcpInstallUrl,
  mcpSignInSetup,
  type ClaudeMcpScope,
  type McpSetupClient,
  type McpSetupClientId,
} from '../utils/ide-configs';

type KeyClient = Exclude<McpSetupClient, 'Claude Desktop / Claude web'>;

export function mcpSetupCommand(
  client: KeyClient,
  key: string,
  origin: string,
  url = origin + '/mcp/v1'
): string {
  const header = shellQuote('Authorization: Bearer ' + key);
  switch (client) {
    case 'Claude Code':
      return `claude mcp add --transport http --scope user preloop ${shellQuote(url)} --header ${header}`;
    case 'Gemini CLI':
      return `gemini mcp add --transport http --scope user --header ${header} preloop ${shellQuote(url)}`;
    case 'Codex CLI':
      return `export PRELOOP_MCP_KEY=${shellQuote(key)} && codex mcp add preloop --url ${shellQuote(url)} --bearer-token-env-var PRELOOP_MCP_KEY`;
    case 'Cursor': {
      const link = cursorMcpInstallUrl({
        url,
        headers: { Authorization: 'Bearer ' + key },
      });
      return `cursor --open-url ${shellQuote(link)}`;
    }
    case 'VS Code':
      return `code --add-mcp ${shellQuote(JSON.stringify({ name: 'preloop', type: 'http', url, headers: { Authorization: 'Bearer ' + key } }))}`;
  }
}

@customElement('mcp-setup-dialog')
export class MCPSetupDialog extends LitElement {
  static styles = [
    consoleDialogStyles,
    css`
      sl-dialog {
        --width: 38rem;
        font-size: var(--console-text-body, 0.875rem);
      }
      h3 {
        font-size: var(--console-text-card-title, 0.9375rem);
        margin: 0 0 var(--sl-spacing-small);
      }
      p {
        margin: var(--sl-spacing-small) 0;
      }
      section {
        padding-block: var(--sl-spacing-medium);
        border-block-end: 1px solid var(--console-hairline);
      }
      .command {
        display: flex;
        align-items: flex-start;
        gap: var(--sl-spacing-x-small);
        background: var(--console-page);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
        margin-block: var(--sl-spacing-small);
      }
      pre {
        flex: 1;
        min-width: 0;
        margin: 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .scope {
        max-width: 18rem;
        margin-block: var(--sl-spacing-medium);
      }
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 0.8125rem);
      }
      sl-details {
        margin-top: var(--sl-spacing-medium);
      }
      sl-details::part(base) {
        background: transparent;
        border-color: var(--console-hairline);
      }
    `,
  ];
  @property() setSlug = '';
  @state() private sets: ToolSet[] | null = null;
  @property({ type: Boolean }) open = false;
  @state() private client: McpSetupClientId = 'claude-code';
  @state() private scope: ClaudeMcpScope = 'project';
  @state() private key = '';
  @state() private pending = false;
  @state() private error = '';
  @state() private connections: ConnectedMcpClient[] | null = null;
  @state() private connectionError = '';
  @state() private revoking = false;

  private async loadConnections() {
    const generation = this.generation;
    this.connections = null;
    this.connectionError = '';
    try {
      const [clients, sets] = await Promise.all([
        listConnectedMcpClients(),
        toolSetRequest<ToolSet[]>().catch(() => null),
      ]);
      if (generation === this.generation) this.sets = sets;
      if (generation === this.generation) this.connections = clients;
    } catch {
      if (generation === this.generation)
        this.connectionError = 'Could not load connected clients.';
    }
  }

  private async revoke(client: ConnectedMcpClient) {
    if (this.revoking) return;
    if (
      !(await confirmDialog({
        title: 'Revoke this connection?',
        message: `${client.client_name || 'This client'} will need to sign in again as ${client.user_name} to call tools.`,
        confirmLabel: 'Revoke connection',
        variant: 'danger',
      }))
    )
      return;
    this.revoking = true;
    try {
      await revokeMcpClient(client);
      await this.loadConnections();
    } catch {
      this.connectionError = 'Could not revoke the client. Try again.';
    } finally {
      this.revoking = false;
    }
  }

  private generation = 0;

  protected willUpdate(changed: Map<PropertyKey, unknown>) {
    if (changed.has('open') && !this.open) {
      this.generation++;
      this.connections = null;
      this.connectionError = '';
      this.key = '';
      this.error = '';
      this.pending = false;
    } else if (
      changed.has('open') &&
      this.open &&
      this.shadowRoot?.querySelector(
        'sl-details[summary="Connected clients"][open]'
      )
    ) {
      void this.loadConnections();
    }
  }

  private async createKey() {
    if (this.pending || this.key) return;
    this.pending = true;
    this.error = '';
    const generation = this.generation;
    try {
      const result = await createApiKey(
        `${MCP_SETUP_CLIENTS[this.client]} MCP ${randomUuid().slice(0, 8)}`,
        null,
        'mcp_client'
      );
      if (generation !== this.generation) return;
      if (!result.key)
        throw new Error('The instance did not return an MCP key.');
      if (
        !result.scopes?.length ||
        !result.scopes.every(
          (scope) => scope === 'mcp:read' || scope === 'mcp:write'
        )
      ) {
        throw new Error(
          'The instance did not confirm a tool-scoped key. Review the key in Settings → API Keys.'
        );
      }
      this.key = result.key;
    } catch (error) {
      if (generation === this.generation) {
        this.error =
          error instanceof Error
            ? error.message
            : 'Could not create an MCP key.';
      }
    } finally {
      if (generation === this.generation) this.pending = false;
    }
  }

  private renderCommand(code: string, label: string, keyCommand = false) {
    return html`<div class="command">
      <pre ?data-command=${keyCommand}><code>${code}</code></pre>
      <sl-copy-button .value=${code} copy-label=${label}></sl-copy-button>
    </div>`;
  }

  render() {
    const origin = window.location.origin;
    const client = MCP_SETUP_CLIENTS[this.client];
    const url =
      origin +
      '/mcp/v1' +
      (this.setSlug ? '/gateways/' + encodeURIComponent(this.setSlug) : '');
    const signIn = mcpSignInSetup(client, origin, this.scope, url);
    const connector = client === 'Claude Desktop / Claude web';
    const agentName =
      client === 'VS Code'
        ? 'VSCode / Copilot'
        : connector
          ? 'Claude Desktop'
          : client;
    const command =
      this.open && this.key && !connector
        ? mcpSetupCommand(client, this.key, origin, url)
        : '';
    return html`<sl-dialog
      label="Connect an agent"
      ?open=${this.open}
      @sl-hide=${(event: Event) => {
        if (event.target === event.currentTarget)
          this.dispatchEvent(new CustomEvent('close'));
      }}
    >
      <sl-select
        label="Agent"
        .value=${this.client}
        ?disabled=${this.pending}
        @sl-change=${(e: Event) => {
          this.client = (e.target as HTMLSelectElement)
            .value as McpSetupClientId;
          this.key = '';
          this.error = '';
        }}
      >
        ${Object.entries(MCP_SETUP_CLIENTS).map(
          ([id, name]) => html`<sl-option value=${id}>${name}</sl-option>`
        )}
      </sl-select>
      <section>
        <h3>MCP tools only, without the Preloop CLI</h3>
        <p>
          Sign in to Preloop from your client. Keep your existing model login.
        </p>
        ${
          client === 'Claude Code'
            ? html`<sl-select
                class="scope"
                size="small"
                label="Claude Code scope"
                .value=${this.scope}
                @sl-change=${(event: Event) => {
                  this.scope = (event.target as HTMLSelectElement)
                    .value as ClaudeMcpScope;
                }}
              >
                <sl-option value="project"
                  >Project · shared in .mcp.json</sl-option
                >
                <sl-option value="user">User · all projects</sl-option>
              </sl-select>`
            : nothing
        }
        ${this.renderCommand(signIn.code, connector ? 'Copy server URL' : 'Copy sign-in command')}
        <p>${signIn.instructions}</p>
        <div class="meta">
          <p>${MCP_SIGN_IN_ATTRIBUTION}</p>
          <p>${MCP_SIGN_IN_CREDENTIALS}</p>
        </div>
        ${
          connector
            ? nothing
            : html`<sl-details
                summary="Use a tool-scoped key for headless setup"
              >
                <p>
                  Calls are attributed to the API key and its Preloop owner.
                </p>
                ${
                  command
                    ? html`${this.renderCommand(command, 'Copy key-based setup command', true)}
                      ${
                        client === 'Codex CLI'
                          ? html`<p>
                              Keep PRELOOP_MCP_KEY in the environment where you
                              launch Codex.
                            </p>`
                          : nothing
                      }`
                    : html`<sl-button
                        data-create-key
                        size="small"
                        ?loading=${this.pending}
                        ?disabled=${this.pending}
                        @click=${this.createKey}
                        >Create tool-scoped key</sl-button
                      >`
                }
                ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
              </sl-details>`
        }
      </section>
      <sl-details
        summary="Connected clients"
        @sl-show=${(event: Event) => {
          if (event.target === event.currentTarget) void this.loadConnections();
        }}
      >
        ${this.connectionError ? html`<p role="alert">${this.connectionError}</p>` : nothing}
        ${
          this.connections === null
            ? this.connectionError
              ? nothing
              : html`<p role="status">Loading clients…</p>`
            : this.connections.length
              ? html`<p>Activity counts from the first observed use.</p>
                  ${this.connections.map(
                    (client) =>
                      html`<section>
                        <h3>${client.client_name || 'MCP client'}</h3>
                        <label
                          >Gateway
                          <tool-set-binding
                            .sets=${this.sets}
                            .value=${client.tool_set_id || ''}
                            .path=${'/clients/' + encodeURIComponent(client.user_id) + '/' + encodeURIComponent(client.client_id)}
                            @binding-changed=${(e: CustomEvent<string>) => {
                              client.tool_set_id = e.detail || null;
                            }}
                          ></tool-set-binding
                        ></label>
                        <p>Signed in as ${client.user_name}</p>
                        <p>
                          First use:
                          ${client.first_use ? new Date(client.first_use).toLocaleString() : 'Unobserved'}
                          · Last use:
                          ${client.last_use ? new Date(client.last_use).toLocaleString() : 'Unobserved'}
                          · Tool calls: ${client.tool_calls}
                        </p>
                        <sl-button
                          size="small"
                          variant="danger"
                          outline
                          ?disabled=${this.revoking}
                          @click=${() => this.revoke(client)}
                          >Revoke</sl-button
                        >
                      </section>`
                  )}`
              : html`<p>No signed-in clients.</p>`
        }
      </sl-details>
      <sl-details summary="Full onboarding with the Preloop CLI">
        <p>
          Set up tools, model budgets, and supported approval hooks and console
          control for this agent. Install a Preloop runner on its machine.
        </p>
        ${this.renderCommand(cliInstallCommand(origin, agentName), 'Copy install command')}
        <p>Already installed?</p>
        ${this.renderCommand(`preloop agents onboard ${shellQuote(agentName)}`, 'Copy onboarding command')}
      </sl-details>
    </sl-dialog>`;
  }
}
