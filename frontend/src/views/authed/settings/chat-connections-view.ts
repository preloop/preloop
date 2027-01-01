import { memberName } from '../../../utils/member-name';
import { pinControl } from '../../../components/pin-view';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import { ApiError, getUserProfile } from '../../../api';
import { settingsPager, settingsRows } from './settings-list';
import { settingsBadge, settingsStyles } from './settings-sections';
import type { ConsolePager } from '../../../console-paging';
import { isNewConsole } from '../../../utils/console-preferences';
import { consoleHref } from '../../../console-route-aliases';
import '../../../components/chat-setup-wizard';
import { mounted } from '../../../components/agent-fill';
import type { FormRequest } from '../../../services/console-form';
import {
  createFlow,
  getAccountAgents,
  getFlowPresets,
  getFlowChoices,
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
  deliveryFailureText,
  confirmSlackLink,
  previewSlackLink,
  type SlackPreview,
  testSlackDelivery,
  listChatConnections,
  setApprovalContent,
  type ApprovalContent,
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

interface TestResult {
  message: string;
  receiptId?: string;
  delivery?: ChatDelivery;
  retrying?: boolean;
}

function deliveryDescription(delivery: ChatDelivery): string {
  const format = (value: string) => parseUTCDate(value).toLocaleString();
  const sent = delivery.sent || !!delivery.sent_at;
  const { status, decision } = delivery;
  const failed = ['failed', 'uncertain', 'cancelled'].includes(status);
  let label = status.charAt(0).toUpperCase() + status.slice(1);
  let when = failed
    ? delivery.updated_at || delivery.created_at
    : delivery.created_at;
  if (sent) {
    label = 'Sent';
    when = delivery.sent_at || '';
  } else if (status === 'uncertain') {
    label = 'Delivery unconfirmed';
  } else if (decision && !failed) {
    label = 'Queued';
  }
  const timestamp = when ? format(when) : 'Send time unavailable';
  const details = [label, delivery.destination, timestamp];
  if (sent && decision === 'pending') details.push('Waiting for a decision');
  if (decision && decision !== 'pending') {
    const outcome =
      decision === 'declined'
        ? 'Denied'
        : decision[0].toUpperCase() + decision.slice(1);
    details.push(
      delivery.resolved_at
        ? `${outcome} ${format(delivery.resolved_at)}`
        : outcome
    );
  }
  if (delivery.last_error)
    details.push(deliveryFailureText(delivery.last_error));
  return details.filter(Boolean).join(' · ');
}

/** The newest approval message did not arrive, or nobody can say it did. */
function lastDeliveryFailed(connection: ChatConnection): boolean {
  const health = connection.approval_delivery;
  return (
    !!health?.last_failed_at &&
    (!health.last_delivered_at ||
      Date.parse(health.last_failed_at) >= Date.parse(health.last_delivered_at))
  );
}

function failureWords(connection: ChatConnection): string {
  return connection.approval_delivery?.last_failure_status === 'uncertain'
    ? 'Delivery unconfirmed'
    : 'Delivery failed';
}

function workerWords(connection: ChatConnection): string {
  if (connection.worker_ready) return 'Worker ready';
  return connection.worker_status === 'reconnecting'
    ? 'Worker reconnecting'
    : 'Waiting for worker';
}

@customElement('chat-connections-view')
export class ChatConnectionsView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private chatFlows: Pick<
    Flow,
    'id' | 'name' | 'chat_alias' | 'source_preset_id'
  >[] = [];
  @state() private choicesReady = false;
  @state() private presets: Flow[] = [];
  @state() private agents: ManagedAgentSummary[] = [];
  @state() private targetAgent = '';
  @state() private connections: ChatConnection[] = [];
  @state() private canManage = false;
  @state() private approvalContent?: ApprovalContent | null;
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

  private directory?: ConsolePager<ChatConnection>;
  private receipts?: ConsolePager<ChatDelivery>;
  private release?: () => void;
  @state() private selected = '';
  @state() private search = '';
  @state() private unavailable = false;
  @state() private moreAgents = false;
  @state() private loadingAgents = false;
  private agentOffset = 0;
  private choiceRequest = 0;
  private presetRequest = 0;

  private async openDirectory(): Promise<void> {
    const session = currentConsoleSession();
    if (!session?.enabled) return;
    this.directory?.disconnect();
    this.directory = settingsPager<
      ChatConnection,
      Awaited<ReturnType<typeof listChatConnections>>
    >(session.cache, {
      resource: 'chat',
      path: '/chat/connections',
      filters: { q: this.search.trim() },
      project: (data) => {
        this.canManage = data.can_manage;
        this.approvalContent = data.approval_content;
        if (this.canManage && this.connectSlack) this.showForm = true;
        if (!this.canManage) {
          this.choiceRequest++;
          this.presetRequest++;
          this.showForm = false;
          this.channels = {};
          this.tests = {};
          this.chatFlows = this.presets = this.agents = [];
          this.choicesReady = false;
        }
        return data.connections;
      },
      changed: () => {
        if (this.directory) this.updateConnections(this.directory.rows);
        this.requestUpdate();
      },
      missing: this.clear,
    });
    const directory = this.directory;
    const generation = this.generation;
    await directory.refresh();
    if (this.directory !== directory || generation !== this.generation) return;
    this.loading = false;
    this.scheduleStatusRefresh();
    const selected = this.connections.find((row) => row.id === this.selected);
    if (selected) void this.loadChoices(selected);
  }

  /** Resolve setup choices only for an open, manageable workspace. */
  private async loadChoices(row: ChatConnection): Promise<void> {
    if (!this.canManage) return;
    const generation = this.generation;
    const request = ++this.choiceRequest;
    const current = (): boolean =>
      this.canManage &&
      request === this.choiceRequest &&
      this.selected === row.id &&
      generation === this.generation;
    try {
      if (!this.choicesReady) {
        const flows = await getFlowChoices('chat');
        if (!current()) return;
        this.chatFlows = flows.filter((flow) => flow.chat_alias);
        this.choicesReady = true;
      }
      if (row.provider === 'slack' && row.enabled && !this.presets.length)
        await this.loadPresets(generation);
    } catch {
      if (current())
        this.error = 'Could not load chat setup choices. Refresh to try again.';
    }
  }

  private invalidate(): void {
    currentConsoleSession()?.cache.invalidate(
      'chat',
      'chat.count',
      'settings:Chat',
      'home'
    );
  }

  connectedCallback() {
    super.connectedCallback();
    void this.load();
    if (this.slackOffer) void this.previewOffer(this.slackOffer);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.clear();
  }

  private clear = (): void => {
    this.generation++;
    this.release?.();
    this.directory?.disconnect();
    this.receipts?.disconnect();
    this.directory = this.receipts = undefined;
    this.unavailable = true;
    this.selected = this.search = this.targetAgent = '';
    this.chatFlows = this.presets = this.agents = [];
    this.slackOffer = undefined;
    this.loadingAgents = this.moreAgents = this.choicesReady = false;
    clearTimeout(this.statusTimer);
    this.canManage = false;
    this.approvalContent = undefined;
    this.busy = false;
    this.showForm = false;
    this.error = '';
    this.deliveryConnectionId = '';
    this.channels = {};
    this.tests = {};
    this.clearCode();
    this.connections = [];
    this.deliveries = [];
  };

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
      (!this.deliveryConnectionId &&
        !this.connections.some((c) => c.enabled && c.provider === 'slack'))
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
          if (this.directory) {
            await Promise.all([
              this.directory.refresh(),
              this.refreshReceipts(generation, version),
            ]);
            return;
          }
          const [result] = await Promise.all([
            listChatConnections(),
            this.refreshReceipts(generation, version),
          ]);
          if (
            this.isConnected &&
            this.generation === generation &&
            version === this.actionVersion &&
            !this.busy
          ) {
            this.updateConnections(result.connections);
            this.canManage = result.can_manage;
            this.approvalContent = result.approval_content;
            if (this.canManage && this.connectSlack) this.showForm = true;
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
    const session = await consoleSessionReady();
    if (!this.isConnected || generation !== this.generation) return;
    if (session?.enabled) {
      this.release?.();
      this.unavailable = false;
      this.error = '';
      this.release = session.cache.onDispose(this.clear);
      this.choiceRequest++;
      this.presetRequest++;
      this.chatFlows = this.presets = this.agents = [];
      this.choicesReady = false;
      await this.openDirectory();
      return;
    }
    if (isNewConsole()) return;
    this.loading = true;
    this.choicesReady = false;
    this.chatFlows = [];
    this.presets = [];
    this.error = '';
    try {
      const result = await listChatConnections();
      if (!this.isConnected || generation !== this.generation) return;
      this.updateConnections(result.connections);
      this.canManage = result.can_manage;
      this.approvalContent = result.approval_content;
      if (this.canManage && this.connectSlack) this.showForm = true;
      this.scheduleStatusRefresh();
      if (this.canManage) {
        const flows = await getFlowChoices('chat');
        if (!this.isConnected || generation !== this.generation) return;
        this.chatFlows = flows.filter((flow) => flow.chat_alias);
        this.choicesReady = true;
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
    const request = ++this.presetRequest;
    const [presets, agents] = await Promise.all([
      getFlowPresets(),
      getAccountAgents({ limit: isNewConsole() ? 50 : 100 }).catch(() => {
        if (
          isNewConsole() &&
          request === this.presetRequest &&
          generation === this.generation &&
          this.canManage
        )
          this.error = 'Could not load agents. Refresh to try again.';
        return { items: [], total: 0 };
      }),
    ]);
    if (!this.isConnected || generation !== this.generation) return;
    if (isNewConsole() && (!this.canManage || request !== this.presetRequest))
      return;
    this.agentOffset = agents.items?.length || 0;
    this.moreAgents = this.agentOffset < agents.total;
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

  private async nextAgents(): Promise<void> {
    if (this.loadingAgents || !this.canManage) return;
    const generation = this.generation;
    const request = this.presetRequest;
    this.loadingAgents = true;
    try {
      const page = await getAccountAgents({
        offset: this.agentOffset,
        limit: 50,
      });
      if (generation !== this.generation || !this.canManage) return;
      if (request !== this.presetRequest) return;
      this.agentOffset += page.items.length;
      this.moreAgents = page.items.length > 0 && this.agentOffset < page.total;
      this.agents = [
        ...this.agents,
        ...page.items.filter((a) => getAgentControlState(a).enabled),
      ];
      this.targetAgent ||= this.agents[0]?.id || '';
    } catch {
      if (generation === this.generation)
        this.error = 'Could not load more agents. Try again.';
    } finally {
      if (generation === this.generation) this.loadingAgents = false;
    }
  }

  private async installPreset(connection: ChatConnection, preset: Flow) {
    const generation = this.generation;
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
      if (generation !== this.generation || !this.canManage) return;
      this.chatFlows = [...this.chatFlows, flow];
      if (!connection.default_flow_id) {
        const updated = await setChatDefaultFlow(connection.id, flow.id);
        if (generation !== this.generation) return;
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
    if (this.busy) return;
    this.actionVersion++;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      await action();
      if (generation !== this.generation) return;
      if (this.directory) {
        this.invalidate();
        await this.directory.refresh();
      }
    } catch (error) {
      if (this.isConnected && generation === this.generation) {
        if (this.directory && error instanceof ApiError && error.status === 403)
          this.clear();
        else this.error = this.errorText(error);
      }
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
      if (!this.directory) await this.load();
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
    const session = currentConsoleSession();
    if (session?.enabled) {
      this.receipts?.disconnect();
      this.deliveryConnectionId = connection.id;
      this.receipts = settingsPager<
        ChatDelivery,
        { deliveries: ChatDelivery[] }
      >(session.cache, {
        resource: 'chat-receipts',
        path:
          '/chat/connections/' +
          encodeURIComponent(connection.id) +
          '/deliveries',
        scope: connection.id,
        project: (data) => data.deliveries,
        changed: () => this.requestUpdate(),
        missing: () => {
          this.receipts?.disconnect();
          this.deliveryConnectionId = '';
          this.error = 'Delivery history is unavailable.';
        },
      });
      this.scheduleStatusRefresh();
      await this.receipts.refresh();
      return;
    }
    const generation = this.generation;
    await this.act(async () => {
      const result = await listChatDeliveries(connection.id);
      if (!this.isConnected || generation !== this.generation) return;
      this.deliveries = result.deliveries;
      this.deliveryConnectionId = connection.id;
      this.scheduleStatusRefresh();
    });
  }

  private async refreshReceipts(generation: number, version: number) {
    const current = () =>
      this.isConnected &&
      this.generation === generation &&
      this.actionVersion === version;
    const historyId = this.deliveryConnectionId;
    const history = this.receipts
      ? this.receipts.refresh()
      : historyId
        ? listChatDeliveries(historyId).then(({ deliveries }) => {
            if (current() && this.deliveryConnectionId === historyId)
              this.deliveries = deliveries;
          })
        : undefined;
    const tests = Object.entries(this.tests).filter(
      ([, test]) => test.receiptId
    );
    await Promise.all([
      history,
      ...tests.map(async ([id, test]) => {
        let delivery: ChatDelivery | undefined;
        try {
          const { deliveries } = await listChatDeliveries(id, test.receiptId);
          delivery = deliveries.find((d) => d.id === test.receiptId);
        } catch {
          // Preserve the last confirmed state while the next poll retries.
        }
        if (!current() || this.tests[id] !== test) return;
        if (!delivery) {
          this.tests = { ...this.tests, [id]: { ...test, retrying: true } };
          return;
        }
        const waiting =
          !['failed', 'uncertain', 'cancelled'].includes(delivery.status) &&
          (delivery.decision === 'pending' ||
            (!delivery.decision && delivery.status !== 'delivered'));
        this.tests = {
          ...this.tests,
          [id]: {
            message: test.message,
            delivery,
            receiptId: waiting ? test.receiptId : undefined,
          },
        };
      }),
    ]);
  }

  private async sendTest(connection: ChatConnection, approval: boolean) {
    if (this.busy) return;
    const generation = this.generation;
    const { id } = connection;
    const channel = this.channels[id] || '';
    await this.act(async () => {
      this.tests = { ...this.tests, [id]: { message: 'Sending…' } };
      try {
        const result = await testSlackDelivery(id, channel, approval);
        if (!this.isConnected || this.generation !== generation) return;
        this.tests = {
          ...this.tests,
          [id]: {
            message: result.delivery_id
              ? `Sending test approval · ${channel ? `Slack channel ${channel}` : `DM to ${connection.external_user_id}`}`
              : result.message,
            receiptId: result.delivery_id,
          },
        };
      } catch (error) {
        if (this.isConnected && this.generation === generation)
          this.tests = {
            ...this.tests,
            [id]: { message: this.errorText(error) },
          };
        return;
      }
      // A receipt may still be queued. The regular status poll follows it.
      if (this.tests[id].receiptId) {
        try {
          await this.refreshReceipts(generation, this.actionVersion);
        } catch {
          // Keep the accepted test while the next poll retries the receipt.
        }
      }
    });
  }

  /** Open Connect chat for the person once their access is known. */
  async openConsoleForm({ id, signal }: FormRequest): Promise<void> {
    if (id !== 'chat.connect') return;
    const ready = await mounted(() => (this.loading ? null : this));
    if (!ready || signal.aborted || !this.isConnected || !this.canManage)
      return;
    this.showForm = true;
    signal.addEventListener('abort', () => (this.showForm = false), {
      once: true,
    });
    await this.updateComplete;
  }

  private connectSlack =
    new URLSearchParams(location.search).get('connect') === 'slack';

  private renderForm() {
    return html`<chat-setup-wizard
      data-agent-form="chat.connect"
      .provider=${this.connectSlack ? 'slack' : ''}
      @chat-connection-created=${(
        event: CustomEvent<ChatConnection & { replaced_connection_id?: string }>
      ) => {
        this.connectSlack = false;
        const { replaced_connection_id: replacedId, ...connection } =
          event.detail;
        if (this.directory) {
          this.invalidate();
          this.search = '';
          void this.openDirectory();
        }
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
        if (!isNewConsole() && event.detail.provider === 'slack')
          void this.loadPresets(this.generation).catch((e) => {
            this.error = this.errorText(e);
          });
        this.showForm = false;
      }}
      @chat-setup-cancel=${() => {
        this.connectSlack = false;
        this.showForm = false;
      }}
    ></chat-setup-wizard>`;
  }

  @state() private channels: Record<string, string> = {};
  @state() private tests: Record<string, TestResult> = {};
  @state() private slackOffer = new URLSearchParams(location.hash.slice(1))
    .get('slack-link')
    ?.split('.');

  @state() private preview?: SlackPreview;
  @state() private offerMessage = '';
  @state() private sending = false;
  private member = '';
  private subscribe = false;

  private async previewOffer(offer: string[]): Promise<void> {
    const [id, user, proof] = offer;
    try {
      const [preview, profile] = await Promise.all([
        previewSlackLink(id, user, proof),
        getUserProfile(),
      ]);
      if (offer !== this.slackOffer) return;
      this.selected = id;
      this.member = memberName(profile);
      if (!this.member || preview.slack_user_id !== user) throw new Error();
      if (preview.already_linked)
        this.offerMessage =
          preview.already_linked === 'this'
            ? `Your account is already linked to ${preview.slack_user_label || user}.`
            : 'Your Preloop user is linked to another Slack account. Unlink it in Chat first.';
      else this.preview = preview;
    } catch (error) {
      if (this.slackOffer === offer)
        this.offerMessage =
          error instanceof ApiError && error.status === 404
            ? 'This link belongs to another account.'
            : 'This Slack link has expired or was used. Press the button in Slack again for a new one.';
    }
  }

  private clearFragment(): void {
    history.replaceState(
      history.state,
      '',
      location.pathname + location.search
    );
  }
  private closeOffer(): void {
    this.clearFragment();
    this.slackOffer = undefined;
    this.preview = undefined;
    this.offerMessage = '';
    this.shadowRoot?.querySelector<HTMLElement>('main')?.focus();
  }
  private async acceptOffer(): Promise<void> {
    const offer = this.slackOffer;
    if (!offer || !this.preview || this.sending) return;
    this.sending = true;
    try {
      await confirmSlackLink(offer[0], offer[1], offer[2], this.subscribe);
      if (offer !== this.slackOffer) return;
      this.clearFragment();
      this.offerMessage =
        'Linked. Go back to Slack and press the button again.';
      this.invalidate();
      if (this.directory) await this.directory.refresh();
      else await this.load();
    } catch (error) {
      if (offer === this.slackOffer && !this.offerMessage)
        this.offerMessage =
          error instanceof ApiError
            ? error.message
            : 'Could not link Slack. Try again.';
    } finally {
      this.sending = false;
    }
  }

  private renderOffer() {
    if (!this.slackOffer) return nothing;
    const p = this.preview;
    const url = this.connections.find(
      (row) => row.id === this.slackOffer?.[0]
    )?.open_dm_url;
    return html`<sl-dialog
      open
      label=${p && !this.offerMessage ? `Link Slack account ${p.slack_user_label || p.slack_user_id} to your Preloop user?` : 'Link Slack account'}
      @sl-request-close=${(event: Event) => {
        if (this.sending) event.preventDefault();
      }}
      @sl-after-hide=${(event: Event) => {
        if (event.target === event.currentTarget) this.closeOffer();
      }}
    >
      ${
        this.offerMessage
          ? html`<p role="status">${this.offerMessage}</p>`
          : p
            ? html`<p>
                  Workspace ${p.workspace_name} (${p.workspace_id}). Slack
                  member ID ${p.slack_user_id}. You opened this from a button in
                  Slack.
                </p>
                <p>
                  Anyone using this Slack account will be able to decide
                  requests as ${this.member}. Link only an account that is
                  yours.
                </p>
                <sl-checkbox
                  @sl-change=${(e: Event) => (this.subscribe = (e.target as HTMLInputElement).checked)}
                  >Also send me requests as a direct message in
                  Slack.</sl-checkbox
                >
                <p>
                  This link expires at
                  ${new Date(p.expires_at).toLocaleTimeString()}.
                </p>
                <sl-button
                  slot="footer"
                  variant="primary"
                  ?loading=${this.sending}
                  @click=${this.acceptOffer}
                  >Link Slack account</sl-button
                >`
            : html`<sl-skeleton></sl-skeleton>`
      }
      ${this.offerMessage.startsWith('Linked.') && url ? html`<sl-button slot="footer" href=${url} target="_blank">Open Slack</sl-button>` : nothing}
      <sl-button
        slot="footer"
        autofocus
        ?disabled=${this.sending}
        @click=${this.closeOffer}
        >${this.offerMessage ? 'Close' : 'Cancel'}</sl-button
      >
    </sl-dialog>`;
  }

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
    const channel = this.channels[connection.id] || '';
    const test = this.tests[connection.id];
    const health = connection.approval_delivery;
    const failure = lastDeliveryFailed(connection);
    return html`<article aria-label=${connection.name}>
      <div class="heading">
        <h2>${connection.name}</h2>
        <sl-badge variant=${connection.enabled ? 'success' : 'neutral'}
          >${connection.enabled ? 'Enabled' : 'Disabled'}</sl-badge
        >
        ${failure ? html`<sl-badge variant="danger">${failureWords(connection)}</sl-badge>` : nothing}
      </div>
      ${failure ? html`<p class="delivery-error">${health!.last_failure_destination ? `${health!.last_failure_destination} · ` : nothing}${parseUTCDate(health!.last_failed_at!).toLocaleString()} · ${deliveryFailureText(health!.last_failure || 'Check delivery history for details.')}</p>` : nothing}
      <p>
        ${connection.provider} ·
        ${connection.workspace_id}${showSlackAppId ? html` · App ID ${connection.slack_app_id}` : nothing}
      </p>
      <p role="status">
        Configured · ${workerWords(connection)} ·
        ${connection.callback_seen ? 'Provider event received' : connection.transport === 'direct_message' ? 'Direct messages' : 'Awaiting provider callback'}
      </p>
      <p>
        ${connection.linked ? `Your account is linked (${connection.external_user_id}).` : 'Your account is not linked yet.'}
      </p>
      ${
        connection.linked && connection.provider === 'slack'
          ? html`<p>
              Approval DMs to ${connection.external_user_id} are
              ${connection.approval_notifications ? 'on' : 'off'}.
              <a
                href=${consoleHref('/console/settings/notification-preferences')}
                >Notification preferences</a
              >
            </p>`
          : nothing
      }
      ${this.canManage ? html`<p class="endpoint">Request URL: <code>${ingressUrl}</code><sl-copy-button value=${ingressUrl} copy-label="Copy request URL"></sl-copy-button></p>` : nothing}
      ${
        this.canManage && this.choicesReady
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
                                  </sl-select>
                                  ${isNewConsole() && this.moreAgents ? html`<sl-button ?loading=${this.loadingAgents} @click=${() => this.nextAgents()}>Load more agents</sl-button>` : nothing}`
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
                        help-text=${channel ? `Slack channel ${channel}. Invite the app to this channel.` : connection.linked ? `DM to ${connection.external_user_id}. For a channel, copy its ID from the channel’s About tab.` : 'Enter a channel ID or link your account to test a direct message.'}
                        .value=${channel}
                        @sl-input=${(e: Event) => (this.channels = { ...this.channels, [connection.id]: (e.target as HTMLInputElement).value.trim() })}
                      ></sl-input>
                      ${[false, true].map(
                        (approval) =>
                          html`<sl-button
                            ?disabled=${this.busy}
                            @click=${() => this.sendTest(connection, approval)}
                            >${approval ? 'Test approval' : 'Send test message'}</sl-button
                          >`
                      )}
                      <p role="status">
                        ${test?.delivery ? deliveryDescription(test.delivery) : test?.message}${test?.retrying ? ' · Could not refresh delivery status. Retrying…' : nothing}
                      </p>`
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
          ? html`<div class="delivery-history" aria-label="My delivery history">
              <h3>My delivery history</h3>
              ${
                this.receipts
                  ? settingsRows(
                      this.receipts,
                      'receipts',
                      'No deliveries yet.',
                      (delivery) =>
                        html`<div
                          class="entry-body"
                          tabindex="-1"
                          data-row-focus
                        >
                          ${deliveryDescription(delivery)}
                        </div>`
                    )
                  : this.deliveries.length
                    ? html`<ul>
                        ${this.deliveries.map((delivery) => html`<li>${deliveryDescription(delivery)}</li>`)}
                      </ul>`
                    : html`<p>No deliveries yet.</p>`
              }
            </div>`
          : nothing
      }
    </article>`;
  }

  private filterWorkspaces(value: string): void {
    this.search = value;
    this.selected = this.deliveryConnectionId = this.error = '';
    this.receipts?.disconnect();
    this.receipts = undefined;
    this.clearCode();
    void this.openDirectory();
  }

  private renderDirectory() {
    if (this.unavailable)
      return html`<p role="alert">Chat is unavailable in this scope.</p>`;
    return html`<div class="settings-controls">
        <input
          type="search"
          aria-label="Find a workspace"
          placeholder="Workspace or provider"
          maxlength="200"
          .value=${this.search}
          @input=${(event: Event) => this.filterWorkspaces((event.target as HTMLInputElement).value)}
        />
        ${pinControl('chat', {})}
        ${this.search ? html`<sl-button size="small" @click=${() => this.filterWorkspaces('')}>Clear filters</sl-button>` : nothing}
        <sl-button size="small" ?disabled=${this.busy} @click=${this.load}
          >Refresh</sl-button
        >
      </div>
      ${this.showForm && this.canManage ? this.renderForm() : nothing}
      ${settingsRows(
        this.directory,
        'workspaces',
        this.search
          ? 'No matching workspaces.'
          : 'No chat services are connected.',
        (row) =>
          html` <details
            .open=${this.selected === row.id}
            @toggle=${(event: Event) => {
              const open = (event.target as HTMLDetailsElement).open;
              if (
                (!open && this.selected !== row.id) ||
                (open && this.selected === row.id)
              )
                return;
              this.selected = open ? row.id : '';
              this.deliveryConnectionId = '';
              this.receipts?.disconnect();
              this.receipts = undefined;
              this.clearCode();
              if (open) void this.loadChoices(row);
            }}
          >
            <summary class="entry">
              <strong>${row.name}</strong>
              ${row.enabled && lastDeliveryFailed(row) ? settingsBadge(failureWords(row), 'danger') : row.enabled && !row.worker_ready ? settingsBadge(workerWords(row), 'warning') : settingsBadge(row.enabled ? 'Enabled' : 'Disabled', row.enabled ? 'success' : 'neutral')}
              <small
                >${row.provider} ·
                ${row.linked ? row.external_user_id || 'Linked' : 'Not linked'}</small
              >
            </summary>
            ${this.selected === row.id ? html`<div class="entry-body">${this.renderConnection(row)}</div>` : nothing}
          </details>`
      )} `;
  }

  private renderApprovalContent() {
    const choices = this.approvalContent;
    if (!choices) return nothing;
    const toggle = (key: keyof ApprovalContent, label: string) => html`
      <sl-switch
        .checked=${choices[key]}
        ?disabled=${this.busy}
        @sl-change=${(event: Event) => {
          const control = event.target as HTMLInputElement;
          const enabled = control.checked;
          control.checked = choices[key];
          const generation = this.generation;
          void this.act(async () => {
            const saved = await setApprovalContent(key, enabled);
            if (generation === this.generation) this.approvalContent = saved;
          });
        }}
        >${label}</sl-switch
      >
    `;
    return html`<section
      class="approval-content"
      aria-labelledby="content-heading"
    >
      <h2 id="content-heading">Request text in chat approvals</h2>
      <p>
        Show the message, body or code in approval notifications for this
        account. Your chat provider stores this text. Everyone in a channel can
        read it.
      </p>
      <div class="actions">
        ${toggle('direct_messages', 'Direct messages')}
        ${toggle('channels', 'Channels')}
      </div>
    </section>`;
  }

  render() {
    return html`${this.renderOffer()}<view-header
        headerText=${isNewConsole() ? 'Chat' : 'Chat connections'}
        description=${isNewConsole() ? 'Link an identity and check which messages reach your workspace.' : ''}
      >
        ${
          isNewConsole() && this.loading && !this.canManage && !this.unavailable
            ? html`<sl-skeleton
                slot="main-column"
                effect="none"
                aria-hidden="true"
              ></sl-skeleton>`
            : isNewConsole() && this.canManage && !this.showForm
              ? html`
                  <sl-button
                    size="small"
                    slot="main-column"
                    data-action="create"
                    variant="primary"
                    ?disabled=${this.busy}
                    @click=${() => (this.showForm = true)}
                    >Connect chat</sl-button
                  >
                `
              : nothing
        }
      </view-header>
      <main tabindex="-1" class=${isNewConsole() ? 'workspace' : ''}>
        ${
          isNewConsole()
            ? html`
                <h2>Workspaces</h2>
                <p>
                  Link your account to receive messages. Choose alerts in
                  <a href="/console/settings/personal/notifications"
                    >Notifications</a
                  >
                </p>
                <details>
                  <summary>What this allows</summary>
                  <p>
                    The assistant can read flows you can see. Starting a flow
                    needs an explicit command and permission. A message cannot
                    grant a decision outside your assignment.
                  </p>
                </details>
              `
            : html`<p>
                  Ask Preloop about your agents and spend, receive approval
                  requests, and send notes to running sessions from your team's
                  chat.
                </p>
                <p>
                  Link your own account to use your existing permissions. Slack
                  approval routes can send approval requests to a channel, to
                  approvers’ DMs, or both.
                  <a
                    href=${consoleHref('/console/settings/notification-preferences')}
                    >Personal notification preferences</a
                  >
                </p>`
        }
        ${this.renderApprovalContent()}
        ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
        ${
          isNewConsole()
            ? this.renderDirectory()
            : this.loading
              ? html`<p role="status">Loading chat connections…</p>`
              : html`
                  <div class="actions">
                    <sl-button ?disabled=${this.busy} @click=${this.load}
                      >Refresh</sl-button
                    >${
                      this.canManage && !isNewConsole()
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
    settingsStyles,
    css`
      ${unsafeCSS(consoleStyles)}
    `,
    css`
      :host {
        display: block;
      }
      a {
        color: var(--sl-color-primary-700);
      }
      .approval-content {
        margin-block: 1.25rem;
        padding: 1rem;
        border: 1px solid var(--sl-color-neutral-300);
        border-radius: var(--sl-border-radius-medium);
      }
      .approval-content h2 {
        font-size: 1rem;
        margin: 0;
      }
      .approval-content p {
        margin: 0.5rem 0 1rem;
      }
      .approval-content .actions {
        gap: 1.5rem;
        flex-wrap: wrap;
      }
      sl-skeleton[slot='main-column'] {
        min-width: 7rem;
        min-height: var(--sl-input-height-small);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .workspace sl-button::part(base),
        .workspace summary,
        sl-button[data-action='create']::part(base),
        sl-skeleton[slot='main-column'] {
          min-height: 44px;
        }
      }
      main.workspace {
        max-width: none;
        background: var(--console-surface);
        border: var(--console-card-border);
        border-radius: var(--sl-border-radius-large);
        padding: var(--sl-spacing-medium);
        overflow-wrap: anywhere;
      }
      .workspace h2 {
        margin-top: 0;
        font-size: var(--console-text-card-title);
      }
      .workspace details {
        margin-block: var(--sl-spacing-medium);
      }
      .workspace summary {
        cursor: pointer;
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
      .delivery-history h3 {
        font-size: var(--sl-font-size-medium);
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
      }
      .delivery-history ul {
        margin: 0;
        padding: 0;
        list-style: none;
      }
      .delivery-history li {
        overflow-wrap: anywhere;
        padding: var(--sl-spacing-x-small) 0;
        border-top: 1px solid var(--sl-color-neutral-200);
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
      .delivery-error,
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
    `,
  ];
}
