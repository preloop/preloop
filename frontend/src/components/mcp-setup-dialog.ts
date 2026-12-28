import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import './upstream-connections';
import type { MCPServer } from './mcp-server-card';
import './preloop-deploy-wizard';
import { type McpMode, mcpModeSelector, mcpEndpoint } from './mcp-discovery';
import {
  assignmentBlocker,
  type MemberAccess,
  type ToolSet,
} from '../services/tool-sets';
import type { ConsoleSession } from '../console-session';
import {
  knownState,
  signInError,
  verifySignInViewer,
  temporarySignInFailure,
  watchPendingSignIns,
  type ConnectionState,
} from '../utils/mcp-sign-in';
import { request } from './tool-directory';
import { createApiKey } from '../api';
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

type ClientServer = Pick<
  MCPServer,
  | 'id'
  | 'name'
  | 'auth_type'
  | 'connection_mode'
  | 'member_connection_state'
  | 'member_sign_in_error'
  | 'is_shared'
> & { status?: string };

interface ClientSetup {
  member: string;
  bound: string | null;
  agent_id?: string | null;
  slug: string | null;
  sets: { id: string; slug: string; enabled?: boolean }[];
  servers: {
    id: string;
    name: string;
    auth: string;
    mode: string;
    state?: ConnectionState;
    sign_in_error?: string | null;
    assignment?: string;
  }[];
}

/** Resolve the same effective intersection as the personal client wizard.
 * Keep only server summaries in the open dialog, never provider identities.
 */
export async function clientServers(
  session: ConsoleSession,
  signal: AbortSignal,
  selection?: { id: string; slug: string }
): Promise<ClientServer[]> {
  if (selection && (!selection.id || !selection.slug))
    throw new Error('Choose a tool set before connecting.');
  const path =
    '/agents/connections/setup' +
    (selection ? '?selection=' + encodeURIComponent(selection.id) : '');
  const data = await request<ClientSetup>(path, { signal, cache: 'no-store' });
  if (
    signal.aborted ||
    session.cache.disposed ||
    data.member !== session.cache.scope.effectivePerson ||
    data.bound !== null ||
    data.agent_id ||
    data.slug !== (selection?.slug ?? null) ||
    (selection &&
      !data.sets.some(
        (set) =>
          set.id === selection.id &&
          set.slug === selection.slug &&
          set.enabled !== false
      ))
  )
    throw new Error('Tool set access changed.');
  return data.servers
    .filter((s) => s.mode === 'per_member')
    .map((s) => ({
      id: s.id,
      name: s.name,
      auth_type: s.auth,
      connection_mode: 'per_member',
      member_connection_state:
        !s.assignment && knownState(s.state) ? s.state : null,
      member_sign_in_error: s.assignment
        ? null
        : signInError(s.state, s.sign_in_error),
    }));
}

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
        overflow-wrap: anywhere;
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
      a {
        color: var(--sl-color-primary-700);
      }
      sl-switch {
        margin-top: var(--sl-spacing-medium);
      }
      .scope {
        max-width: 18rem;
        margin-block: var(--sl-spacing-medium);
      }
      .provider {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: var(--sl-spacing-x-small);
        overflow-wrap: anywhere;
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
  /** The New tool set row can already have an explicit URL choice. */
  @property({ attribute: false }) initialMode: McpMode = 'native';
  @property({ attribute: false }) servers: ClientServer[] = [];
  @property({ attribute: false }) assignedSets: string[] = [];
  /** The personal endpoint can inherit a set without directly assigning it. */
  @property() inheritedSlug = '';
  @property() setSlug = '';
  @property() setId = '';
  @property({ attribute: false }) selectedSet: ToolSet | null = null;
  @property() setName = '';
  @property() setupBlocker = '';
  @property({ type: Boolean }) open = false;
  @state() private client: McpSetupClientId = 'claude-code';
  @state() private custom = false;
  private focusCustomName = false;
  @state() private scope: ClaudeMcpScope = 'project';
  @state() private key = '';
  @state() private mcpMode: McpMode = 'native';
  @state() private pending = false;
  @state() private error = '';
  private generation = 0;
  @state() private scopeChanged = false;
  @property({ attribute: false }) clientSession?: ConsoleSession;
  @property({ attribute: false }) clientAccess?: MemberAccess;

  private async checkedServers(signal: AbortSignal): Promise<ClientServer[]> {
    const session = this.clientSession;
    if (!session || session.cache.disposed) throw new Error('Session changed.');
    const selection = this.setId
      ? { id: this.setId, slug: this.setSlug }
      : undefined;
    const [access, servers] = await Promise.all([
      request<MemberAccess>('/tool-sets/mine', { signal, cache: 'no-store' }),
      clientServers(session, signal, selection),
    ]);
    if (
      signal.aborted ||
      session.cache.disposed ||
      assignmentBlocker(access) ||
      JSON.stringify(access) !== JSON.stringify(this.clientAccess) ||
      (selection && !access.can_manage) ||
      servers.length !== this.servers.length ||
      servers.some(
        (row, i) =>
          row.id !== this.servers[i].id ||
          row.name !== this.servers[i].name ||
          row.auth_type !== this.servers[i].auth_type
      )
    )
      throw new Error('Access changed.');
    return servers;
  }

  private readonly signInCurrent = watchPendingSignIns(
    this,
    () =>
      !!this.clientSession &&
      this.open &&
      !this.blocker &&
      !this.custom &&
      this.servers.some((s) => s.member_connection_state === 'connecting'),
    async (signal) => {
      const previous = this.servers;
      const generation = this.generation;
      const current = () =>
        this.signInCurrent() &&
        !signal.aborted &&
        generation === this.generation &&
        previous === this.servers &&
        this.open &&
        !this.pending &&
        !this.custom &&
        !this.blocker;
      if (!current()) return;
      try {
        await verifySignInViewer(signal);
        if (!current()) return;
        const servers = await this.checkedServers(signal);
        if (
          current() &&
          servers.some(
            (row, i) =>
              row.member_connection_state !==
                previous[i].member_connection_state ||
              row.member_sign_in_error !== previous[i].member_sign_in_error
          )
        )
          this.servers = servers;
      } catch (error) {
        if (current() && !temporarySignInFailure(error))
          this.scopeChanged = true;
      }
    },
    () => {
      this.scopeChanged = true;
    }
  );

  private get blocker(): string {
    return this.scopeChanged
      ? 'Tool set access changed. Reopen setup to review the endpoint.'
      : this.setupBlocker;
  }

  protected willUpdate(changed: Map<PropertyKey, unknown>) {
    if (changed.has('open')) this.scopeChanged = false;
    else if (
      this.open &&
      ['setSlug', 'setId', 'inheritedSlug', 'selectedSet'].some((key) =>
        changed.has(key)
      )
    )
      this.scopeChanged = true;
    if ((changed.has('open') && !this.open) || this.blocker) {
      this.generation++;
      this.custom = false;
      this.mcpMode = 'native';
      this.key = '';
      this.error = '';
      this.pending = false;
    }
    if (changed.has('open') && this.open && !this.blocker)
      this.mcpMode = this.initialMode;
  }

  disconnectedCallback(): void {
    this.open = false;
    this.generation++;
    this.key = this.error = '';
    this.pending = this.custom = false;
    this.mcpMode = 'native';
    super.disconnectedCallback();
  }

  private async createKey(): Promise<void> {
    if (
      !this.isConnected ||
      !this.open ||
      this.blocker ||
      this.pending ||
      this.key
    )
      return;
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

  private async returnToAgent(): Promise<void> {
    this.custom = false;
    await this.updateComplete;
    const agent = this.renderRoot.querySelector<LitElement>('#agent');
    if (!agent) return;
    await agent.updateComplete;
    if (this.open && agent.isConnected) agent.focus();
  }

  render() {
    return html`<sl-dialog
      label="Connect an agent"
      ?open=${this.open}
      @sl-hide=${(event: Event) => {
        if (this.isConnected && event.target === event.currentTarget)
          this.dispatchEvent(new CustomEvent('close'));
      }}
    >
      ${
        this.blocker
          ? html`<p role="alert">${this.blocker}</p>`
          : this.custom && this.open
            ? html`<preloop-deploy-wizard
                initial-path="custom"
                initial-usage="mcp"
                .focusNameOnOpen=${this.focusCustomName}
                .mcpMode=${this.setSlug || !this.inheritedSlug ? this.mcpMode : 'native'}
                .initialSet=${this.selectedSet}
                .initialSetSlug=${this.setSlug}
                .initialSetId=${this.setId}
                @deploy-cancel=${this.returnToAgent}
                @deploy-wizard-done=${() => this.dispatchEvent(new CustomEvent('close'))}
              ></preloop-deploy-wizard>`
            : this.renderClientSetup()
      }
    </sl-dialog>`;
  }

  private renderClientSetup() {
    if (!this.open) return nothing;
    const personal = this.servers.filter(
      (server) =>
        server.connection_mode === 'per_member' &&
        !server.is_shared &&
        server.status !== 'disabled'
    );
    const origin = window.location.origin;
    const client = MCP_SETUP_CLIENTS[this.client];
    const url = mcpEndpoint(this.setSlug || this.inheritedSlug, this.mcpMode);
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
    return html` ${
        this.setSlug
          ? html`<p data-selection>
              Selected tool set ·
              <strong>${this.setName || this.setSlug}</strong>
            </p>`
          : nothing
      }
      ${
        this.assignedSets.length
          ? html`<p>
                Access is limited to tools shared by all your assigned sets
                (${this.assignedSets.join(', ')}).
              </p>
              ${this.mcpMode !== 'native' ? nothing : html`<code>${url}</code>`}`
          : nothing
      }
      ${
        this.open && personal.length
          ? html`<section>
              <h3>Your connections</h3>
              ${personal.map(
                (server) =>
                  html`<p class="provider">
                    <strong>${server.name}</strong
                    ><upstream-connections
                      .summary=${server}
                      .checkBinding=${
                        this.clientSession
                          ? async (signal: AbortSignal) => {
                              const rows = await this.checkedServers(signal);
                              return (
                                this.open &&
                                !this.blocker &&
                                rows.some(
                                  (r) =>
                                    r.id === server.id &&
                                    r.member_connection_state ===
                                      server.member_connection_state &&
                                    r.member_sign_in_error ===
                                      server.member_sign_in_error
                                )
                              );
                            }
                          : undefined
                      }
                    ></upstream-connections>
                  </p>`
              )}
            </section>`
          : nothing
      }
      <sl-select
        id="agent"
        label="Agent"
        .value=${this.client}
        ?disabled=${this.pending}
        @sl-change=${(e: Event) => {
          const value = (e.target as HTMLSelectElement).value;
          if (value === 'custom') {
            this.focusCustomName = (e.currentTarget as HTMLElement).matches(
              ':focus-within'
            );
            this.custom = true;
          } else this.client = value as McpSetupClientId;
          this.key = '';
          this.error = '';
        }}
      >
        ${Object.entries(MCP_SETUP_CLIENTS).map(
          ([id, name]) => html`<sl-option value=${id}>${name}</sl-option>`
        )}
        <sl-option value="custom">Custom agent or any MCP client</sl-option>
      </sl-select>
      ${mcpModeSelector(this.mcpMode, (mode) => (this.mcpMode = mode))}
      ${
        this.mcpMode !== 'native' && !connector
          ? this.renderCommand(
              url,
              this.mcpMode === 'code'
                ? 'Copy Code Mode URL'
                : 'Copy discovery URL'
            )
          : nothing
      }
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
      <p>
        <a
          href=${consoleHref('/console/tools?tab=clients')}
          @click=${(event: MouseEvent) => {
            if (
              !event.metaKey &&
              !event.ctrlKey &&
              !event.shiftKey &&
              !event.altKey
            ) {
              this.dispatchEvent(new CustomEvent('close'));
            }
          }}
          >Manage connected clients</a
        >
      </p>
      <sl-details summary="Full onboarding with the Preloop CLI">
        <p>
          Set up tools, model budgets, and supported approval hooks and console
          control for this agent. Install a Preloop runner on its machine.
        </p>
        ${this.renderCommand(cliInstallCommand(origin, agentName), 'Copy install command')}
        <p>Already installed?</p>
        ${this.renderCommand(`preloop agents onboard ${shellQuote(agentName)}`, 'Copy onboarding command')}
      </sl-details>`;
  }
}
