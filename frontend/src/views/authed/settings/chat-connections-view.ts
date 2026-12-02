import '../../../components/chat-setup-wizard';
import {
  createFlow,
  getAccountAgents,
  getFlowPresets,
  getFlows,
} from '../../../api';
import { getAgentControlState } from '../../../utils/agent-control';
import type { Flow, ManagedAgentSummary } from '../../../types';
import { ConsoleStatus } from '../../../controllers/console-status';
import { parseUTCDate } from '../../../utils/date';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '../../../components/view-header';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  createChatLinkCode,
  confirmSlackLink,
  testSlackDelivery,
  listChatConnections,
  linkCommand,
  listChatDeliveries,
  setChatConnectionEnabled,
  setChatDefaultFlow,
  unlinkChatIdentity,
} from '../../../services/chat-api';
import type {
  ChatConnection,
  ChatDelivery,
  ChatLinkCode,
} from '../../../services/chat-api';

@customElement('chat-connections-view')
export class ChatConnectionsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private chatFlows: Flow[] = [];
  @state() private presets: Flow[] = [];
  @state() private agents: ManagedAgentSummary[] = [];
  @state() private targetAgent = '';
  @state() private connections: ChatConnection[] = [];
  @state() private canManage = false;
  @state() private loading = true;
  @state() private busy = false;
  @state() private error = '';
  @state() private showForm = false;
  @state() private linkCode: (ChatLinkCode & { connectionId: string }) | null =
    null;
  @state() private deliveries: ChatDelivery[] = [];
  @state() private deliveryConnectionId = '';
  private generation = 0;
  private actionVersion = 0;
  private statusTimer: ReturnType<typeof setTimeout> | undefined;
  private expiryTimer: ReturnType<typeof setTimeout> | undefined;

  connectedCallback() {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.generation++;
    clearTimeout(this.statusTimer);
    this.canManage = false;
    this.busy = false;
    this.showForm = false;
    this.error = '';
    this.deliveryConnectionId = '';
    this.clearCode();
    this.connections = [];
    this.deliveries = [];
  }

  private clearCode() {
    clearTimeout(this.expiryTimer);
    this.linkCode = null;
  }

  private updateConnections(connections: ChatConnection[]) {
    this.connections = connections;
    if (
      this.linkCode &&
      connections.some((c) => c.id === this.linkCode?.connectionId && c.linked)
    ) {
      this.clearCode();
    }
  }

  private scheduleStatusRefresh() {
    clearTimeout(this.statusTimer);
    if (
      !this.isConnected ||
      !this.connections.some((c) => c.enabled && c.provider === 'slack')
    )
      return;
    const generation = this.generation;
    this.statusTimer = setTimeout(async () => {
      try {
        if (
          document.visibilityState === 'visible' &&
          !this.busy &&
          !this.loading
        ) {
          const version = this.actionVersion;
          const result = await listChatConnections();
          if (
            this.isConnected &&
            this.generation === generation &&
            version === this.actionVersion &&
            !this.busy
          ) {
            this.updateConnections(result.connections);
            this.canManage = result.can_manage;
          }
        }
      } catch {
        // Keep the last known status and retry on the next poll.
      } finally {
        if (this.generation === generation) this.scheduleStatusRefresh();
      }
    }, 5000);
  }

  private async load() {
    const generation = this.generation;
    this.loading = true;
    this.error = '';
    try {
      const result = await listChatConnections();
      if (!this.isConnected || generation !== this.generation) return;
      this.updateConnections(result.connections);
      this.canManage = result.can_manage;
      this.scheduleStatusRefresh();
      if (this.canManage) {
        const flows = await getFlows({ limit: 1000 });
        if (!this.isConnected || generation !== this.generation) return;
        this.chatFlows = Array.isArray(flows)
          ? flows.filter(
              (flow) =>
                flow.chat_alias &&
                flow.is_enabled &&
                flow.git_clone_config?.publication_mode !== 'read_only'
            )
          : [];
        if (
          result.connections.some((c) => c.provider === 'slack' && c.enabled)
        ) {
          await this.loadPresets(generation);
        }
      }
      if (!this.canManage) {
        this.showForm = false;
      }
    } catch (error) {
      if (this.isConnected && generation === this.generation)
        this.error = this.errorText(error);
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async loadPresets(generation: number) {
    const [presets, agents] = await Promise.all([
      getFlowPresets(),
      getAccountAgents({ limit: 100 }).catch(() => ({ items: [] })),
    ]);
    if (!this.isConnected || generation !== this.generation) return;
    this.presets = Array.isArray(presets)
      ? presets.filter(
          (p) => p.slug === 'ask-preloop' || p.slug === 'ask-agent'
        )
      : [];
    this.agents = (agents.items || []).filter(
      (a) => getAgentControlState(a).enabled
    );
    if (!this.agents.some((a) => a.id === this.targetAgent))
      this.targetAgent = this.agents[0]?.id || '';
  }

  private async installPreset(connection: ChatConnection, preset: Flow) {
    const relay = preset.slug === 'ask-agent';
    await this.act(async () => {
      const flow = await createFlow({
        name: preset.name,
        source_preset_id: preset.id,
        chat_alias: relay ? 'agent' : 'preloop',
        prompt_template: preset.prompt_template,
        description: preset.description,
        agent_type: preset.agent_type,
        agent_config: {
          ...preset.agent_config,
          ...(relay ? { target_agent_id: this.targetAgent } : {}),
        },
        trigger_event_source: 'chat',
        trigger_event_types: ['chat_question'],
        is_enabled: true,
        allowed_mcp_servers: [],
        allowed_mcp_tools: [],
      });
      this.chatFlows = [...this.chatFlows, flow];
      if (!connection.default_flow_id) {
        const updated = await setChatDefaultFlow(connection.id, flow.id);
        this.connections = this.connections.map((c) =>
          c.id === updated.id ? updated : c
        );
      }
    });
  }

  private errorText(error: unknown): string {
    return error instanceof Error
      ? error.message
      : 'Unable to update chat connections.';
  }

  private async act(action: () => Promise<void>) {
    this.actionVersion++;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await action();
      if (generation !== this.generation) return;
    } catch (error) {
      if (this.isConnected && generation === this.generation)
        this.error = this.errorText(error);
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async link(connection: ChatConnection) {
    const generation = this.generation;
    this.clearCode();
    await this.act(async () => {
      const code = await createChatLinkCode(connection.id);
      if (!this.isConnected || generation !== this.generation) return;
      const remaining = Date.parse(code.expires_at) - Date.now();
      if (!Number.isFinite(remaining) || remaining <= 0) {
        throw new Error('This linking code has expired. Generate a new code.');
      }
      this.linkCode = { ...code, connectionId: connection.id };
      this.expiryTimer = setTimeout(
        () => this.clearCode(),
        Math.min(remaining, 2_147_483_647)
      );
    });
  }

  private async unlink(connection: ChatConnection) {
    const generation = this.generation;
    await this.act(async () => {
      await unlinkChatIdentity(connection.id);
      if (!this.isConnected || generation !== this.generation) return;
      this.clearCode();
      await this.load();
    });
  }

  private async setDefault(connection: ChatConnection, flowId: string) {
    const generation = this.generation;
    await this.act(async () => {
      const updated = await setChatDefaultFlow(
        connection.id,
        flowId === 'none' ? null : flowId
      );
      if (!this.isConnected || generation !== this.generation) return;
      this.connections = this.connections.map((row) =>
        row.id === updated.id ? updated : row
      );
    });
  }

  private async toggle(connection: ChatConnection) {
    const generation = this.generation;
    await this.act(async () => {
      const updated = await setChatConnectionEnabled(
        connection.id,
        !connection.enabled
      );
      if (!this.isConnected || generation !== this.generation) return;
      this.connections = this.connections.map((row) =>
        row.id === updated.id ? updated : row
      );
      this.scheduleStatusRefresh();
    });
  }

  private async showDeliveries(connection: ChatConnection) {
    const generation = this.generation;
    await this.act(async () => {
      const result = await listChatDeliveries(connection.id);
      if (!this.isConnected || generation !== this.generation) return;
      this.deliveries = result.deliveries;
      this.deliveryConnectionId = connection.id;
    });
  }

  private renderForm() {
    return html`<chat-setup-wizard
      @chat-connection-created=${(
        event: CustomEvent<ChatConnection & { replaced_connection_id?: string }>
      ) => {
        const { replaced_connection_id: replacedId, ...connection } =
          event.detail;
        this.connections = [
          ...this.connections
            .filter((row) => row.id !== connection.id)
            .map((row) =>
              row.id === replacedId ? { ...row, enabled: false } : row
            ),
          connection,
        ];
        if (replacedId && this.linkCode?.connectionId === replacedId)
          this.clearCode();
        this.scheduleStatusRefresh();
        if (event.detail.provider === 'slack')
          void this.loadPresets(this.generation).catch((e) => {
            this.error = this.errorText(e);
          });
        this.showForm = false;
      }}
      @chat-setup-cancel=${() => {
        this.showForm = false;
      }}
    ></chat-setup-wizard>`;
  }

  @state() private channel = '';
  @state() private slackResult = '';
  @state() private slackOffer = new URLSearchParams(location.hash.slice(1))
    .get('slack-link')
    ?.split('.');

  private renderConnection(connection: ChatConnection) {
    const ingressUrl = new URL(connection.ingress_url, window.location.origin)
      .href;
    const code =
      this.linkCode?.connectionId === connection.id ? this.linkCode : null;
    const linkingCommand = code ? linkCommand(connection, code) : '';
    const showSlackAppId =
      connection.slack_app_id &&
      this.connections.some(
        (c) =>
          c.id !== connection.id &&
          c.provider === 'slack' &&
          c.name === connection.name
      );
    return html`<article aria-label=${connection.name}>
      <div class="heading">
        <h2>${connection.name}</h2>
        <sl-badge variant=${connection.enabled ? 'success' : 'neutral'}
          >${connection.enabled ? 'Enabled' : 'Disabled'}</sl-badge
        >
      </div>
      <p>
        ${connection.provider} ·
        ${connection.workspace_id}${showSlackAppId ? html` · App ID ${connection.slack_app_id}` : nothing}
      </p>
      <p role="status">
        Configured ·
        ${connection.worker_ready ? 'Worker ready' : connection.worker_status === 'reconnecting' ? 'Worker reconnecting' : 'Waiting for worker'}
        ·
        ${connection.callback_seen ? 'Provider event received' : connection.transport === 'direct_message' ? 'Direct messages' : 'Awaiting provider callback'}
      </p>
      <p>
        ${connection.linked ? `Your account is linked (${connection.external_user_id}).` : 'Your account is not linked yet.'}
      </p>
      ${this.canManage ? html`<p class="endpoint">Request URL: <code>${ingressUrl}</code><sl-copy-button value=${ingressUrl} copy-label="Copy request URL"></sl-copy-button></p>` : nothing}
      ${
        this.canManage
          ? html` <sl-select
              label="Default chat flow"
              help-text="Used for ask TEXT without an alias. Plain messages keep their existing behavior."
              data-field="default-flow"
              .value=${connection.default_flow_id || 'none'}
              ?disabled=${this.busy}
              @sl-change=${(e: Event) => this.setDefault(connection, (e.target as HTMLSelectElement).value)}
            >
              <sl-option value="none">No default</sl-option>
              ${this.chatFlows.map((flow) => html`<sl-option value=${flow.id!}>${flow.name} (${flow.chat_alias})</sl-option>`)}
            </sl-select>`
          : nothing
      }
      ${
        connection.provider === 'slack' && connection.enabled
          ? html`
              ${
                this.slackOffer?.[0] === connection.id && !connection.linked
                  ? html`<sl-button
                      variant="primary"
                      @click=${() =>
                        this.act(async () => {
                          await confirmSlackLink(
                            connection.id,
                            this.slackOffer![1],
                            this.slackOffer![2]
                          );
                          this.slackOffer = undefined;
                          history.replaceState(
                            null,
                            '',
                            location.pathname + location.search
                          );
                          await this.load();
                        })}
                      >Link my Preloop account to Slack user
                      ${this.slackOffer[1]}</sl-button
                    >`
                  : nothing
              }
              ${
                this.canManage
                  ? this.presets
                      .filter(
                        (p) =>
                          !this.chatFlows.some(
                            (f) =>
                              f.source_preset_id === p.id ||
                              f.chat_alias ===
                                (p.slug === 'ask-agent' ? 'agent' : 'preloop')
                          )
                      )
                      .map(
                        (p) => html`
                          ${
                            p.slug === 'ask-agent'
                              ? html`<sl-select
                                  label="Onboarded agent"
                                  .value=${this.targetAgent}
                                  help-text=${this.agents.length ? 'The selected agent receives each question.' : 'Connect an agent with Agent Control to enable this preset.'}
                                  @sl-change=${(e: Event) => (this.targetAgent = (e.target as HTMLSelectElement).value)}
                                >
                                  ${this.agents.map((a) => html`<sl-option value=${a.id}>${a.display_name || a.id}</sl-option>`)}
                                </sl-select>`
                              : nothing
                          }
                          <sl-button
                            ?disabled=${this.busy || (p.slug === 'ask-agent' && !this.targetAgent)}
                            @click=${() => this.installPreset(connection, p)}
                            >Add
                            ${p.name}${connection.default_flow_id ? '' : ' as default'}</sl-button
                          >
                        `
                      )
                  : nothing
              }
              <p>
                DM <code>help</code> to list flows. Start with
                <code>ask ALIAS QUESTION</code>. Mention the bot again for each
                channel thread reply.
              </p>
              ${
                this.canManage
                  ? html`<sl-input
                        label="Test destination"
                        placeholder="Channel ID, or leave empty for your linked DM"
                        help-text="Invite the app to the channel. Copy its ID from the bottom of the channel’s About tab."
                        .value=${this.channel}
                        @sl-input=${(e: Event) => (this.channel = (e.target as HTMLInputElement).value.trim())}
                      ></sl-input>
                      ${[false, true].map(
                        (approval) =>
                          html`<sl-button
                            ?disabled=${this.busy}
                            @click=${() => {
                              if (this.busy) return;
                              return this.act(async () => {
                                this.slackResult = '';
                                this.slackResult = (
                                  await testSlackDelivery(
                                    connection.id,
                                    this.channel,
                                    approval
                                  )
                                ).message;
                              });
                            }}
                            >${approval ? 'Test approval' : 'Send test message'}</sl-button
                          >`
                      )}
                      <p role="status">${this.slackResult}</p>`
                  : nothing
              }
            `
          : nothing
      }
      <div class="actions">
        ${
          connection.linked
            ? html`<sl-button
                data-action="unlink"
                ?disabled=${this.busy}
                @click=${() => this.unlink(connection)}
                >Unlink my account</sl-button
              >`
            : html`<sl-button
                data-action="link"
                ?disabled=${this.busy || !connection.enabled}
                @click=${() => this.link(connection)}
                >Link my account</sl-button
              >`
        }
        <sl-button
          data-action="deliveries"
          ?disabled=${this.busy}
          @click=${() => this.showDeliveries(connection)}
          >My delivery history</sl-button
        >
        ${this.canManage ? html`<sl-button data-action="toggle" ?disabled=${this.busy} @click=${() => this.toggle(connection)}>${connection.enabled ? 'Disable' : 'Enable'} connection</sl-button>` : nothing}
      </div>
      ${
        code
          ? html`<div class="link-code" role="status">
              <p>${code.instruction}</p>
              <code>${linkingCommand}</code
              ><sl-copy-button
                value=${linkingCommand}
                copy-label="Copy linking command"
              ></sl-copy-button>
              <p>
                Expires ${parseUTCDate(code.expires_at).toLocaleTimeString()}.
                Keep this code private.
              </p>
              <sl-button
                @click=${() => {
                  this.clearCode();
                  void this.load();
                }}
                >I've sent the code — refresh</sl-button
              >
            </div>`
          : nothing
      }
      ${
        this.deliveryConnectionId === connection.id
          ? html`<div aria-label="My delivery history">
              ${
                this.deliveries.length
                  ? html`<ul>
                      ${this.deliveries.map((delivery) => html`<li>${delivery.status} · ${parseUTCDate(delivery.created_at).toLocaleString()}${delivery.last_error ? html`<span role="status"> — ${delivery.last_error}</span>` : nothing}</li>`)}
                    </ul>`
                  : html`<p>No deliveries yet.</p>`
              }
            </div>`
          : nothing
      }
    </article>`;
  }

  render() {
    return html`<view-header headerText="Chat connections"></view-header>
      <main>
        <p>
          Ask Preloop about your agents and spend, receive approval requests,
          and send notes to running sessions from your team's chat.
        </p>
        <p>
          Link your own account to use your existing permissions. Slack
          workflows can send approval requests to a channel, to approvers’ DMs,
          or both.
        </p>
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        ${
          this.loading
            ? html`<p role="status">Loading chat connections…</p>`
            : html`
                <div class="actions">
                  <sl-button ?disabled=${this.busy} @click=${this.load}
                    >Refresh</sl-button
                  >${
                    this.canManage
                      ? html`<sl-button
                          data-action="create"
                          variant="primary"
                          ?disabled=${this.busy}
                          @click=${() => {
                            this.showForm = true;
                          }}
                          >Add connection</sl-button
                        >`
                      : nothing
                  }
                </div>
                ${this.showForm && this.canManage ? this.renderForm() : nothing}
                ${this.connections.length ? this.connections.map((row) => this.renderConnection(row)) : html`<p>No chat services are connected.${!this.canManage ? ' Ask an administrator to add one.' : ''}</p>`}
              `
        }
      </main>`;
  }

  static styles = [
    css`
      ${unsafeCSS(consoleStyles)}
    `,
    css`
      :host {
        display: block;
      }
      main {
        max-width: 850px;
        padding: var(--sl-spacing-large);
      }
      article,
      form {
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-large);
        margin-top: var(--sl-spacing-large);
      }
      h2 {
        font-size: var(--sl-font-size-large);
        margin: 0;
      }
      .heading,
      .actions {
        display: flex;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
        align-items: center;
      }
      sl-input,
      sl-select {
        margin-bottom: var(--sl-spacing-medium);
      }
      a {
        color: var(--sl-color-primary-600);
      }
      .link-code {
        margin-top: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium);
        background: var(--sl-color-neutral-50);
      }
      code,
      .endpoint {
        overflow-wrap: anywhere;
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
    `,
  ];
}
