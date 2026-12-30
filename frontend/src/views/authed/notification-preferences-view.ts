import '../../components/question-defaults-setting';
import '../../components/approval-readiness';
import { hasPermission } from '../../permissions';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { settingsPager, settingsRows } from './settings/settings-list';
import type { ConsolePager } from '../../console-paging';
import {
  currentConsoleSession,
  consoleSessionReady,
} from '../../console-session';
import { consoleHref } from '../../console-route-aliases';
import { isNewConsole } from '../../utils/console-preferences';
import '../../components/browser-alerts';
import '../../components/view-header';
import { loadCapabilities } from '../../capabilities';
import { REST_API_PREFIX } from '../../api-path';
import consoleStyles from '../../styles/console-styles.css?inline';
import { ConsoleStatus } from '../../controllers/console-status';
import { html, css, nothing, unsafeCSS } from 'lit';
import {
  listChatConnections,
  listChatDeliveries,
  sendTestChatApproval,
  linkCommand,
  setChatApprovalNotifications,
  type ChatConnection,
  type ChatLinkCode,
} from '../../services/chat-api';
import { relativeTime } from '../../utils/relative-time';
import { customElement, state } from 'lit/decorators.js';
import type { WebhookEndpoint } from '../../types';
import {
  AuthedElement,
  getFeatures,
  getUserProfile,
  getWebhookEndpoints,
  sendWebhookTest,
} from '../../api';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/qr-code/qr-code.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { consoleDialogStyles } from '../../styles/console-dialog';
import { debugLog } from '../../utils/debug';
import { parseUTCDate } from '../../utils/date';

interface NotificationPreferences {
  id: string;
  preferred_channel: string;
  enable_email: boolean;
  enable_mobile_push: boolean;
  stagger_email?: boolean;
  mobile_device_tokens?: Array<{
    platform: string;
    token: string;
    registered_at: string;
  }>;
}

interface QRCodeData {
  token: string;
  qr_data: string;
  expires_at: string;
  expires_in_seconds: number;
}

/** Per-device outcome of an admin diagnostic test send. */
interface TestPushDeviceResult {
  platform: string;
  token: string;
  transport: string;
  success: boolean;
  error?: string | null;
  error_reason?: string | null;
  remediation?: string | null;
  project_id?: string | null;
  status_code?: number | null;
}

interface TestPushResult {
  kind: string;
  request_id: string;
  sent: number;
  failed: number;
  results: TestPushDeviceResult[];
}

@customElement('notification-preferences-view')
export class NotificationPreferencesView extends AuthedElement {
  @state() private chatAvailable = false;
  @state() private mailMissing = false;
  @state() private chatConnections: ChatConnection[] = [];
  @state() private chatLink?: { id: string; code: ChatLinkCode };
  @state() private chatError = '';
  @state() private chatTesting = new Set<string>();
  @state() private chatTestResults: Record<string, string> = {};
  @state() private loadingChat = false;
  @state() private slackMissing = false;
  @state() private manageChat = false;
  @state() private canDecide = true;
  @state() private expiredLink = '';
  private pollLink?: number;
  private chatLinkExpiry?: number;

  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private preferences: NotificationPreferences | null = null;

  @state()
  private isLoading = true;

  @state()
  private isSaving = false;

  @state()
  private errorMessage = '';

  @state()
  private successMessage = '';

  @state()
  private showQRDialog = false;

  @state()
  private qrCodeData: QRCodeData | null = null;

  @state()
  private qrExpiry: number = 0;

  @state()
  private isAdmin = false;

  @state() private checks: Record<string, string> = {};
  @state() private endpoints: WebhookEndpoint[] = [];
  @state() private canManageHooks = false;

  private async checkChannel(channel: string, hook?: WebhookEndpoint) {
    const generation = this.generation;
    const id = hook?.id ?? channel;
    this.checks = { ...this.checks, [id]: 'Testing…' };
    let result = 'Test failed. Check this connection.';
    try {
      if (hook) {
        const outcome = await sendWebhookTest(hook.id);
        if (outcome.queued) result = 'Queued. Check Webhooks for the result.';
      } else {
        const data = await this.fetchData(
          REST_API_PREFIX +
            '/notification-preferences/me/test-channel?channel=' +
            channel,
          { method: 'POST' }
        );
        if (data?.sent) result = 'Test accepted by the provider.';
      }
    } catch {
      result =
        channel === 'email'
          ? 'Check your verified email address and mail service.'
          : 'Could not send the test. Check the connection.';
    }
    if (this.generation === generation)
      this.checks = { ...this.checks, [id]: result };
  }

  private testButton(
    channel: string,
    label: string,
    connected: boolean,
    hook?: WebhookEndpoint
  ) {
    const result = this.checks[hook?.id ?? channel];
    return html`<div>
      <sl-button
        size="small"
        ?disabled=${!connected}
        ?loading=${result === 'Testing…'}
        @click=${() => this.checkChannel(channel, hook)}
        >Test ${label}</sl-button
      >
      ${result ? html`<p class="preference-description" role="status">${result}</p>` : nothing}
    </div>`;
  }

  @state()
  private isSendingTest: 'approval' | 'question' | null = null;

  /**
   * When this page connected. A device_registered event stamped before that
   * happened before the operator opened the page, so it is history and not
   * news: announcing it as "registered successfully" on load was wrong.
   */
  private pageOpenedAt = 0;

  /**
   * How far the server clock is allowed to trail this browser's clock before
   * a genuinely fresh registration would be mistaken for a replay. The stamp
   * comes from the server (datetime.now(UTC)) and the comparison from the
   * browser, so the two can disagree; one minute of slack costs us nothing
   * (a replayed event is minutes to days old) and keeps a slightly skewed
   * server from silencing a real registration.
   */
  private static readonly REPLAY_CLOCK_SKEW_MS = 60_000;

  @state()
  private testResult: TestPushResult | null = null;

  @state()
  private testError = '';

  private qrExpiryInterval: any = null;
  private unsubscribe?: () => void;
  private unsubscribeStateChange?: () => void;

  static styles = [
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      /* No page geometry here: the shell owns the width and the side inset
         (styles/console-styles.css, "The page box"). */
      :host {
        display: block;
      }

      /* The console sheet (loaded for its chip recipe) makes .header a
         flex row; this page stacks its title over its description. */
      .header {
        display: block;
        min-height: 0;
        margin-bottom: var(--sl-spacing-large);
      }

      .header h1 {
        margin: 0 0 var(--sl-spacing-x-small) 0;
        font-size: var(--console-text-h1, 1.625rem);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-900);
      }

      .header p {
        margin: 0;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-medium);
      }

      .content {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }

      .section-title {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        margin: 0 0 var(--sl-spacing-medium) 0;
        color: var(--sl-color-neutral-900);
      }

      /* Hairline rows, not boxes: DESIGN.md depth limit two means nothing
         inside a card gets its own border. */
      .preference-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--console-hairline);
      }

      /* The card edge ends the list; a rule right above it is a second edge. */
      .preference-row:last-of-type {
        border-bottom: none;
      }

      .preference-label {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }

      .preference-switch::part(label) {
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-900);
      }

      /* The switch carries its own label (so assistive tech announces it);
         the description lines up under that label, past the track. */
      .preference-switch + .preference-description {
        padding-inline-start: calc(
          var(--sl-toggle-size-medium) * 2 + var(--sl-spacing-x-small)
        );
      }

      .preference-description {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .header a {
        color: var(--sl-color-primary-700);
      }
      .chat-delivery {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        padding-inline-start: calc(
          var(--sl-toggle-size-medium) * 2 + var(--sl-spacing-x-small)
        );
      }

      .chat-delivery-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
        margin-block: var(--sl-spacing-2x-small);
      }

      .devices-list {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .device-item {
        display: flex;
        justify-content: space-between;
        align-items: center;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-medium) 0;
        border-bottom: 1px solid var(--console-hairline);
      }

      .devices-list .device-item:last-of-type {
        border-bottom: none;
      }

      .device-info {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
      }

      .device-platform {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }

      .device-details {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }

      .device-token {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-neutral-600);
      }

      .device-date {
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color);
      }

      .qr-container {
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: var(--sl-spacing-medium);
        padding: var(--sl-spacing-large);
      }

      .qr-code-wrapper {
        padding: var(--sl-spacing-large);
        background: white;
        border-radius: var(--sl-border-radius-medium);
        box-shadow: var(--sl-shadow-large);
      }

      .qr-instructions {
        text-align: center;
        max-width: 400px;
      }

      .qr-instructions h4 {
        margin: 0 0 var(--sl-spacing-small) 0;
        font-size: var(--sl-font-size-large);
        font-weight: var(--sl-font-weight-semibold);
      }

      .qr-instructions p {
        margin: 0;
        color: var(--sl-color-neutral-600);
        line-height: 1.5;
      }

      .qr-expiry {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-warning-700);
        font-weight: var(--sl-font-weight-semibold);
      }

      .app-store-links {
        display: flex;
        justify-content: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-large);
      }

      /* Two links to an app store are not the primary action of this page:
         they are default buttons under one sentence. */
      .app-store-links .hint {
        width: 100%;
        text-align: center;
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        margin-bottom: var(--sl-spacing-small);
      }

      .loading {
        display: flex;
        justify-content: center;
        align-items: center;
        min-height: 400px;
      }

      /* Admin test-send: a diagnostic panel, kept quiet until it has something
       to say. Colour is reserved for the pass/fail verdict. */
      .test-send-card {
        margin-bottom: var(--sl-spacing-large);
      }

      .test-send-header {
        margin-bottom: var(--sl-spacing-medium);
      }

      .test-send-title {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
      }

      .test-send-actions {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
      }

      .test-send-hint,
      .test-send-alert {
        margin-top: var(--sl-spacing-small);
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }

      .test-results {
        margin-top: var(--sl-spacing-medium);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-small);
      }

      .test-results-summary {
        font-size: var(--sl-font-size-small);
        font-weight: var(--sl-font-weight-semibold);
        color: var(--sl-color-neutral-600);
      }

      .test-result-item {
        border: 1px solid var(--sl-color-neutral-200);
        border-left-width: 3px;
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
      }

      .test-result-item.ok {
        border-left-color: var(--sl-color-success-600);
      }

      .test-result-item.failed {
        border-left-color: var(--sl-color-danger-600);
      }

      .test-result-head {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }

      .test-result-meta {
        font-size: var(--sl-font-size-x-small);
        color: var(--console-meta-color);
      }

      .test-result-meta code,
      .test-result-error code {
        font-family: var(--sl-font-mono);
      }

      /* The verbatim provider error is the point of this panel — make it
       readable and selectable rather than truncating it. */
      .test-result-error {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-x-small);
        color: var(--sl-color-danger-700);
        word-break: break-word;
        user-select: text;
      }

      .test-result-remediation {
        font-size: var(--sl-font-size-small);
        color: var(--sl-color-neutral-600);
      }
    `,
  ];

  private chatPager?: ConsolePager<ChatConnection>;
  private generation = 0;
  @state() private expired = false;
  private release?: () => void;

  private clearScope = (): void => {
    this.generation++;
    this.expired = true;
    this.isLoading = this.isSaving = false;
    this.testResult = this.isSendingTest = null;
    this.testError = this.errorMessage = this.successMessage = '';
    this.release?.();
    this.chatPager?.disconnect();
    this.chatPager = undefined;
    this.clearChatLink();
    this.checks = {};
    this.endpoints = [];
    this.canManageHooks = false;
    this.chatAvailable = this.isAdmin = false;
    this.chatTestResults = {};
    this.chatError = '';
    this.handleCloseQRDialog();
    this.chatTesting = new Set();
    this.chatConnections = [];
    this.slackMissing = this.manageChat = false;
    this.expiredLink = '';
    this.pending = {};
    this.preferences = null;
    this.unsubscribe?.();
    this.unsubscribeStateChange?.();
  };

  async connectedCallback() {
    super.connectedCallback();
    const generation = this.generation;
    const session = await consoleSessionReady();
    if (!this.isConnected || generation !== this.generation) return;
    if (session?.enabled)
      this.release = session.cache.onDispose(this.clearScope);
    this.expired = false;
    this.pageOpenedAt = Date.now();
    void getFeatures()
      .then(({ features }) => {
        if (generation === this.generation)
          this.mailMissing = features?.email_delivery === false;
      })
      .catch(() => undefined);
    await this.loadPreferences();
    if (generation !== this.generation) return;
    void this.fetchAdminStatus();
    void loadCapabilities().then((capabilities) => {
      if (generation !== this.generation) return;
      this.chatAvailable = capabilities.has('chat_connections');
      if (this.chatAvailable) {
        this.loadingChat = true;
        void this.loadChatConnections().finally(() => {
          if (generation === this.generation) this.loadingChat = false;
        });
      }
    });

    // Connect to WebSocket for real-time device registration updates
    try {
      debugLog('[NotificationPrefs] Setting up device_registered subscription');

      this.unsubscribe = unifiedWebSocketManager.subscribe(
        'device_registered',
        (message: any) => {
          debugLog(
            '[NotificationPrefs] Received device_registered event:',
            message
          );

          // A registration this page asked for (the QR dialog is open) is
          // always news. Anything else is announced only when it carries a
          // timestamp from after this page opened ("after" allows for clock
          // skew between server and browser). An event with no usable
          // timestamp cannot prove it is new, so it is treated as a replay:
          // the device list still refreshes, quietly.
          const initiatedHere = this.showQRDialog;
          if (!initiatedHere && !this.isFreshRegistration(message)) {
            debugLog(
              '[NotificationPrefs] Treating device_registered event as history'
            );
            void this.loadPreferences({ background: true });
            return;
          }

          // Close QR dialog if open
          if (initiatedHere) {
            debugLog('[NotificationPrefs] Closing QR dialog');
            this.handleCloseQRDialog();
          }

          // Reload preferences to show new device
          void this.loadPreferences({ background: true });

          // Show success message
          const platform =
            message?.platform === 'ios'
              ? 'iOS'
              : message?.platform === 'android'
                ? 'Android'
                : null;
          this.successMessage = platform
            ? `${platform} device registered successfully`
            : 'Device registered successfully';
          setTimeout(() => (this.successMessage = ''), 5000);
        }
      );

      // Track connection state changes
      this.unsubscribeStateChange = unifiedWebSocketManager.onStateChange(
        (state) => {
          debugLog('[NotificationPrefs] WebSocket state:', state);
        }
      );

      debugLog('[NotificationPrefs] Subscription setup complete');
    } catch (error) {
      console.error('Failed to setup WebSocket subscription:', error);
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this.clearScope();
    if (this.qrExpiryInterval) {
      clearInterval(this.qrExpiryInterval);
    }
  }

  /** Only admins can see detailed device diagnostics. */
  private async fetchAdminStatus() {
    try {
      const generation = this.generation;
      const user = await getUserProfile();
      if (generation !== this.generation) return;
      this.canDecide = hasPermission(
        currentConsoleSession()?.permissions ?? user?.permissions,
        'decide_approvals'
      );
      this.isAdmin = user?.is_superuser || false;
      const permissions =
        currentConsoleSession()?.permissions ?? user?.permissions;
      this.canManageHooks = hasPermission(permissions, 'manage_policies');
      if (this.canManageHooks) {
        const endpoints = await getWebhookEndpoints().catch(() => []);
        if (generation === this.generation && Array.isArray(endpoints))
          this.endpoints = endpoints;
      }
    } catch {
      this.isAdmin = false;
    }
  }

  private get hasRegisteredDevices(): boolean {
    return (this.preferences?.mobile_device_tokens?.length ?? 0) > 0;
  }

  /**
   * Send a clearly-labelled TEST notification over the real push path.
   *
   * The backend creates no approval request, so nothing is gated on the
   * result and approving or declining it on the device has no effect.
   */
  private async handleSendTest(kind: 'approval' | 'question') {
    this.isSendingTest = kind;
    this.testResult = null;
    this.testError = '';

    const generation = this.generation;
    try {
      const data = await this.fetchData(
        REST_API_PREFIX + '/notification-preferences/me/test-push',
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ kind }),
        }
      );

      if (generation !== this.generation) return;
      if (!data) {
        throw new Error('Test send failed');
      }

      this.testResult = data as TestPushResult;
    } catch (error: any) {
      if (generation !== this.generation) return;
      this.testError = error?.message || 'Failed to send test notification';
    } finally {
      if (generation === this.generation) this.isSendingTest = null;
    }
  }

  private renderTestSendSection() {
    if (!this.isAdmin) {
      return '';
    }

    return html`
      <sl-card class="test-send-card">
        <div class="test-send-header">
          <div>
            <div class="test-send-title">
              <h2 class="section-title" style="margin: 0;">
                Test push delivery
              </h2>
              <sl-badge class="chip" variant="neutral" pill>Admin</sl-badge>
            </div>
            <div class="preference-description">
              Sends a clearly labelled test over the real delivery path and
              reports exactly what the push provider said. Nothing is gated on
              it: no approval request is created, and responding to it on the
              device has no effect.
            </div>
          </div>
        </div>

        <div class="test-send-actions">
          <sl-button
            size="small"
            variant="primary"
            ?disabled=${
              !this.hasRegisteredDevices || this.isSendingTest !== null
            }
            ?loading=${this.isSendingTest === 'approval'}
            @click=${() => this.handleSendTest('approval')}
          >
            <sl-icon slot="prefix" name="shield-check"></sl-icon>
            Send test approval
          </sl-button>
          <sl-button
            size="small"
            ?disabled=${
              !this.hasRegisteredDevices || this.isSendingTest !== null
            }
            ?loading=${this.isSendingTest === 'question'}
            @click=${() => this.handleSendTest('question')}
          >
            <sl-icon slot="prefix" name="chat-dots"></sl-icon>
            Send test question
          </sl-button>
        </div>

        ${
          !this.hasRegisteredDevices
            ? html`<div class="test-send-hint">
                Register a device below to enable test sends.
              </div>`
            : ''
        }
        ${
          this.testError
            ? html`<sl-alert variant="danger" open class="test-send-alert">
                <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                ${this.testError}
              </sl-alert>`
            : ''
        }
        ${this.testResult ? this.renderTestResult(this.testResult) : ''}
      </sl-card>
    `;
  }

  private renderTestResult(result: TestPushResult) {
    return html`
      <div class="test-results">
        <div class="test-results-summary">
          ${result.sent} delivered &middot; ${result.failed} failed
        </div>
        ${result.results.map(
          (device) => html`
            <div class="test-result-item ${device.success ? 'ok' : 'failed'}">
              <div class="test-result-head">
                <sl-badge
                  class="chip"
                  pill
                  variant=${device.success ? 'success' : 'danger'}
                >
                  ${device.success ? 'Delivered' : 'Failed'}
                </sl-badge>
                <span class="test-result-meta">
                  ${device.platform === 'ios' ? 'iOS' : 'Android'} &middot;
                  ${device.transport} &middot;
                  ${isNewConsole() ? 'Device' : html`<code>${device.token}</code>`}
                </span>
              </div>
              ${
                device.error
                  ? html`<div class="test-result-error">
                      ${
                        device.error_reason
                          ? html`<strong>${device.error_reason}</strong>: `
                          : ''
                      }${device.error}
                    </div>`
                  : ''
              }
              ${
                device.remediation
                  ? html`<div class="test-result-remediation">
                      ${device.remediation}
                    </div>`
                  : ''
              }
              ${
                device.project_id
                  ? html`<div class="test-result-meta">
                      Server Firebase project:
                      <code>${device.project_id}</code>
                    </div>`
                  : ''
              }
            </div>
          `
        )}
      </div>
    `;
  }

  /**
   * Whether a `device_registered` event happened while this page was open.
   * Server timestamps may lack a zone, so they are read as UTC.
   */
  private isFreshRegistration(message: unknown): boolean {
    const raw = (message as { registered_at?: unknown } | null)?.registered_at;
    if (typeof raw !== 'string' || raw.trim() === '') return false;
    const registeredAt = parseUTCDate(raw).getTime();
    if (!Number.isFinite(registeredAt)) return false;
    return (
      registeredAt >=
      this.pageOpenedAt - NotificationPreferencesView.REPLAY_CLOCK_SKEW_MS
    );
  }

  /**
   * Load the caller's preferences. A background refresh keeps the page on
   * screen instead of swapping it for the full-page spinner.
   */
  private async loadPreferences(options: { background?: boolean } = {}) {
    const generation = this.generation;
    try {
      if (!options.background) this.isLoading = true;
      const data = await this.fetchData(
        REST_API_PREFIX + '/notification-preferences/me'
      );

      if (!data) {
        throw new Error('Failed to load preferences');
      }

      if (generation !== this.generation) return;
      this.preferences = data;
      this.errorMessage = '';
    } catch (error: any) {
      if (generation !== this.generation) return;
      this.errorMessage =
        error.message || 'Failed to load notification preferences';
    } finally {
      if (generation === this.generation) this.isLoading = false;
    }
  }

  /** Persist a single preference field via PUT /notification-preferences/me. */
  private async updatePreference(
    field: string,
    value: string | boolean,
    label: string
  ) {
    if (!this.preferences) return;

    const generation = this.generation;
    try {
      this.isSaving = true;
      const data = await this.fetchData(
        REST_API_PREFIX + '/notification-preferences/me',
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ [field]: value }),
        }
      );

      if (generation !== this.generation) return;
      if (!data) {
        throw new Error(`Failed to update ${label}`);
      }

      this.preferences = data;
      this.successMessage = 'Preference updated successfully';
      setTimeout(() => (this.successMessage = ''), 3000);
    } catch (error: any) {
      if (generation !== this.generation) return;
      this.errorMessage = error.message || 'Failed to update preference';
    } finally {
      if (generation === this.generation) this.isSaving = false;
    }
  }

  private async handleChannelChange(e: any) {
    await this.updatePreference(
      'preferred_channel',
      e.target.value,
      'channel preference'
    );
  }

  private clearChatLink() {
    window.clearTimeout(this.chatLinkExpiry);
    window.clearInterval(this.pollLink);
    this.chatLink = undefined;
  }

  private directoryInfo(data: {
    connections: ChatConnection[];
    can_manage: boolean;
    providers_connected?: string[];
  }) {
    this.manageChat = !!data.can_manage;
    this.slackMissing =
      !(
        data.providers_connected?.includes('slack') ??
        data.connections?.some((c) => c.enabled && c.provider === 'slack')
      ) && !data.connections?.some((c) => c.provider === 'slack' && c.linked);
    return data.connections ?? [];
  }

  private async loadChatConnections() {
    const generation = this.generation;
    const session = currentConsoleSession();
    if (session?.enabled) {
      this.chatPager ??= settingsPager<
        ChatConnection,
        {
          connections: ChatConnection[];
          can_manage: boolean;
          providers_connected?: string[];
        }
      >(session.cache, {
        path: '/chat/connections',
        resource: 'chat',
        filters: { visibility: 'notifications' },
        project: (data) => this.directoryInfo(data),
        changed: () => this.requestUpdate(),
        missing: () => {
          this.chatPager?.disconnect();
          this.chatPager = undefined;
          this.chatAvailable = false;
          this.clearChatLink();
        },
      });
      await this.chatPager.refresh();
      if (
        this.chatPager?.rows.some(
          (row) => row.id === this.chatLink?.id && row.linked
        )
      )
        this.clearChatLink();
      return;
    }
    try {
      const result = await listChatConnections();
      if (generation !== this.generation) return;
      this.chatConnections = this.directoryInfo(result).filter(
        (connection) => connection.enabled || connection.linked
      );
      if (this.chatConnections.find((c) => c.id === this.chatLink?.id)?.linked)
        this.clearChatLink();
      this.chatError = '';
    } catch (error) {
      this.chatError =
        error instanceof Error
          ? error.message
          : 'Could not load chat connections.';
    }
  }

  private async toggleChat(
    connection: ChatConnection,
    toggle: HTMLInputElement
  ) {
    const generation = this.generation;
    this.isSaving = true;
    try {
      const requested = toggle.checked;
      toggle.checked = !!connection.approval_notifications;
      const result = await setChatApprovalNotifications(
        connection.id,
        requested
      );
      if (generation !== this.generation) return;
      this.clearChatLink();
      this.expiredLink = '';
      if (result.link) {
        let polling = false;
        this.pollLink = window.setInterval(async () => {
          if (polling) return;
          polling = true;
          try {
            currentConsoleSession()?.cache.invalidate('chat');
            await this.loadChatConnections();
          } finally {
            polling = false;
          }
        }, 3000);
        this.chatLink = { id: connection.id, code: result.link };
        this.chatLinkExpiry = window.setTimeout(
          () => {
            this.clearChatLink();
            this.expiredLink = connection.id;
          },
          Math.max(
            0,
            parseUTCDate(result.link.expires_at).getTime() - Date.now()
          )
        );
      }
      this.chatConnections = this.chatConnections.map((c) =>
        c.id === connection.id
          ? { ...c, approval_notifications: result.enabled }
          : c
      );
      toggle.checked = result.enabled;
      if (this.chatPager) {
        currentConsoleSession()?.cache.invalidate(
          'chat',
          'chat.count',
          'settings:Chat',
          'settings:Notifications'
        );
        void this.chatPager.refresh();
      }
      this.chatError = '';
    } catch (error) {
      if (generation !== this.generation) return;
      toggle.checked = !!connection.approval_notifications;
      this.chatError =
        error instanceof Error
          ? error.message
          : 'Could not update chat delivery.';
    } finally {
      this.isSaving = false;
    }
  }

  private async testChatApproval(connection: ChatConnection) {
    const generation = this.generation;
    const { id } = connection;
    this.chatTesting = new Set([...this.chatTesting, id]);
    let message = 'Test approval queued.';
    try {
      const job = await sendTestChatApproval(id);
      if (generation !== this.generation) return;
      this.chatTestResults = { ...this.chatTestResults, [id]: message };
      for (let attempt = 0; attempt < 8 && this.isConnected; attempt++) {
        if (generation !== this.generation) return;
        const { deliveries } = await listChatDeliveries(
          id,
          isNewConsole() ? job.id : undefined
        );
        const delivery = deliveries.find((item) => item.id === job.id);
        if (delivery?.status === 'delivered') {
          message = 'Test approval delivered.';
          break;
        }
        if (
          delivery &&
          ['failed', 'cancelled', 'uncertain'].includes(delivery.status)
        ) {
          message = delivery.last_error || 'Test approval delivery failed.';
          break;
        }
        await new Promise((resolve) => window.setTimeout(resolve, 2000));
      }
      if (this.isConnected && generation === this.generation)
        await this.loadChatConnections();
    } catch (error) {
      if (generation !== this.generation) return;
      message =
        error instanceof Error
          ? error.message
          : 'Could not send a test approval.';
    } finally {
      if (generation === this.generation)
        this.chatTestResults = { ...this.chatTestResults, [id]: message };
      const testing = new Set(this.chatTesting);
      testing.delete(id);
      this.chatTesting = testing;
    }
  }

  private renderSlackSetup() {
    const path = consoleHref('/console/settings/chat');
    return html`<div class="preference-row">
      <div class="preference-label">
        <sl-switch disabled
          >Slack
          <sl-badge class="chip" variant="neutral" pill
            >Not connected</sl-badge
          ></sl-switch
        >
        <div class="preference-description">
          Slack is not connected for this account.
          ${
            this.manageChat
              ? html`Once it is, requests you can decide can reach you as a
                  direct message.
                  <div class="chat-delivery-actions">
                    <sl-button size="small" href=${path + '?connect=slack'}
                      >Connect Slack</sl-button
                    >
                  </div>`
              : 'An admin can connect it in Settings > Integrations > Chat.'
          }
        </div>
      </div>
    </div>`;
  }

  private renderChatPreference(connection: ChatConnection) {
    const label = {
      slack: 'Slack',
      mattermost: 'Mattermost',
      discord: 'Discord',
      teams: 'Microsoft Teams',
    }[connection.provider];
    const code =
      this.chatLink?.id === connection.id ? this.chatLink.code : undefined;
    const slack = connection.provider === 'slack';
    const blocked = slack && !this.canDecide;
    const history = connection.approval_delivery;
    const failed =
      history?.last_failed_at &&
      (!history.last_delivered_at ||
        parseUTCDate(history.last_failed_at) >
          parseUTCDate(history.last_delivered_at));
    const broken =
      connection.linked && (connection.worker_ready === false || failed);
    const chip = !connection.enabled
      ? 'Disabled'
      : blocked
        ? 'Nothing to send'
        : code
          ? 'Waiting for your message'
          : broken
            ? 'Not delivering'
            : connection.linked
              ? 'Linked'
              : '';
    const open =
      slack && connection.open_dm_url
        ? html`<sl-button
            size="small"
            href=${connection.open_dm_url}
            target="_blank"
            >Open Slack</sl-button
          >`
        : nothing;
    const description = !connection.enabled
      ? 'This chat connection is disabled.'
      : !slack
        ? 'Receive a private message for approvals you can decide.'
        : blocked
          ? 'You are not an approver in this account. Requests are sent only to people who can decide them.'
          : code
            ? 'Link your Slack account once. Then requests you can decide arrive as a direct message.'
            : broken
              ? connection.worker_ready === false
                ? 'Slack is connected, but messages are not being sent. The chat worker of this install is not running. Requests still reach your Inbox and email.'
                : history?.last_failure
              : connection.linked && !connection.approval_notifications
                ? 'Off. Routes can still post in shared channels. You won’t get approval messages in this direct chat.'
                : 'Requests you can decide arrive as a direct message from Preloop. You decide there.';
    return html`<div class="preference-row">
      <div class="preference-label" style="min-width:0;overflow-wrap:anywhere">
        <sl-switch
          class="preference-switch"
          ?checked=${connection.linked && connection.approval_notifications}
          ?disabled=${this.isSaving || !connection.enabled || blocked || !!code}
          @sl-change=${(event: Event) => this.toggleChat(connection, event.target as HTMLInputElement)}
        >
          ${label}${slack ? '' : ' approvals'} · ${connection.name}
          ${slack && chip ? html`<sl-badge class="chip" variant="neutral" pill>${chip}</sl-badge>` : nothing}
        </sl-switch>
        <div class="preference-description">
          ${description}
          ${this.expiredLink === connection.id ? html`<p role="status">This code expired. Turn the switch on for a new one.</p>` : nothing}
        </div>
        ${
          connection.linked && !blocked
            ? html`<div class="chat-delivery">
                ${
                  slack
                    ? html`<div>
                          Linked as
                          ${connection.external_user_label ? connection.external_user_label + ' (' + connection.external_user_id + ')' : connection.external_user_id}
                        </div>
                        <div class="chat-delivery-actions">
                          ${open}<a
                            href=${consoleHref('/console/settings/chat')}
                            >${broken ? 'Open Chat' : 'Manage the link in Chat'}</a
                          >
                        </div>`
                    : nothing
                }
                <div class="preference-description">
                  Last delivered
                  ${
                    connection.approval_delivery?.last_delivered_at
                      ? parseUTCDate(
                          connection.approval_delivery.last_delivered_at
                        ).toLocaleString()
                      : '—'
                  }
                </div>
                <div class="preference-description">
                  Last failure
                  ${
                    connection.approval_delivery?.last_failed_at
                      ? html`${parseUTCDate(connection.approval_delivery.last_failed_at).toLocaleString()}
                        · ${connection.approval_delivery.last_failure}`
                      : '—'
                  }
                </div>
                ${
                  connection.approval_delivery?.last_cancelled_at
                    ? html`<div class="preference-description">
                        Last cancellation
                        ${parseUTCDate(connection.approval_delivery.last_cancelled_at).toLocaleString()}
                        · ${connection.approval_delivery.last_cancellation}
                      </div>`
                    : ''
                }
                <div class="chat-delivery-actions">
                  <sl-button
                    size="small"
                    ?loading=${this.chatTesting.has(connection.id)}
                    ?disabled=${!connection.enabled}
                    @click=${() => this.testChatApproval(connection)}
                    >Send a test approval to me</sl-button
                  >
                  <sl-button
                    size="small"
                    @click=${() => this.loadChatConnections()}
                    >Refresh delivery status</sl-button
                  >
                </div>
                ${
                  this.chatTestResults[connection.id]
                    ? html`<div class="preference-description" role="status">
                        ${this.chatTestResults[connection.id]}
                      </div>`
                    : ''
                }
              </div>`
            : ''
        }
        ${
          code
            ? html`<div role="status">
                <ol>
                  <li>
                    ${slack ? 'Open your direct messages with Preloop in Slack.' : code.instruction}
                    ${open}
                  </li>
                  <li>
                    Send this message:
                    <code>${linkCommand(connection, code)}</code>
                    <sl-copy-button
                      value=${linkCommand(connection, code)}
                      copy-label="Copy"
                    >
                      <span slot="copy-icon">Copy</span></sl-copy-button
                    >
                  </li>
                </ol>
                <p>
                  The code is yours alone and expires at
                  ${parseUTCDate(code.expires_at).toLocaleTimeString()}. This
                  page updates when ${label} confirms.
                </p>
                <sl-button size="small" @click=${() => this.clearChatLink()}
                  >Cancel</sl-button
                >
              </div>`
            : ''
        }
      </div>
    </div>`;
  }

  @state() private pending: Partial<
    Pick<
      NotificationPreferences,
      'enable_email' | 'enable_mobile_push' | 'stagger_email'
    >
  > = {};

  private async saveNotifications(): Promise<void> {
    if (this.isSaving || !this.preferences || !Object.keys(this.pending).length)
      return;
    this.isSaving = true;
    this.errorMessage = this.successMessage = '';
    const generation = this.generation;
    try {
      const data = await this.fetchData(
        REST_API_PREFIX + '/notification-preferences/me',
        {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(this.pending),
        }
      );
      if (generation !== this.generation) return;
      if (!data) throw Error();
      this.preferences = data;
      this.pending = {};
      currentConsoleSession()?.cache.invalidate('settings:Notifications');
      this.successMessage = 'Notifications saved.';
    } catch {
      if (generation !== this.generation) return;
      this.errorMessage =
        'Could not save notifications. Review your choices and try again.';
    } finally {
      if (generation === this.generation) this.isSaving = false;
    }
  }

  private async handleToggleEmail(e: any) {
    if (isNewConsole()) {
      this.pending = { ...this.pending, enable_email: e.target.checked };
      return;
    }
    await this.updatePreference(
      'enable_email',
      e.target.checked,
      'email preference'
    );
  }

  private async handleToggleMobilePush(e: any) {
    if (isNewConsole()) {
      this.pending = { ...this.pending, enable_mobile_push: e.target.checked };
      return;
    }
    await this.updatePreference(
      'enable_mobile_push',
      e.target.checked,
      'mobile push preference'
    );
  }

  private async handleToggleStaggerEmail(e: any) {
    if (isNewConsole()) {
      this.pending = { ...this.pending, stagger_email: e.target.checked };
      return;
    }
    await this.updatePreference(
      'stagger_email',
      e.target.checked,
      'quiet-alerts preference'
    );
  }

  /** New says when no mail server is set up. The saved choice stays as it is. */
  private get noMail(): boolean {
    return this.mailMissing && isNewConsole();
  }

  private get emailOn(): boolean {
    return Boolean(
      !this.noMail &&
      (this.pending.enable_email ?? this.preferences?.enable_email)
    );
  }

  private get showStaggerToggle(): boolean {
    return Boolean(
      this.emailOn &&
      ((this.pending.enable_mobile_push ??
        this.preferences?.enable_mobile_push) ||
        (this.chatAvailable &&
          (this.chatPager?.rows ?? this.chatConnections).some(
            (c) =>
              c.enabled &&
              c.linked &&
              (c.approval_notifications ||
                (c.provider === 'slack' && this.canDecide))
          )))
    );
  }

  private async handleShowQRCode() {
    const generation = this.generation;
    try {
      const data = await this.fetchData(
        REST_API_PREFIX + '/notification-preferences/me/qr-code'
      );

      if (generation !== this.generation) return;
      if (!data) {
        throw new Error('Failed to generate QR code');
      }

      this.qrCodeData = data;
      this.qrExpiry = this.qrCodeData!.expires_in_seconds;
      this.showQRDialog = true;

      // Start countdown
      this.qrExpiryInterval = setInterval(() => {
        this.qrExpiry--;
        if (this.qrExpiry <= 0) {
          clearInterval(this.qrExpiryInterval);
          this.handleCloseQRDialog();
        }
      }, 1000);
    } catch (error: any) {
      if (generation !== this.generation) return;
      this.errorMessage = error.message || 'Failed to generate QR code';
    }
  }

  private handleCloseQRDialog() {
    this.showQRDialog = false;
    this.qrCodeData = null;
    if (this.qrExpiryInterval) {
      clearInterval(this.qrExpiryInterval);
      this.qrExpiryInterval = null;
    }
  }

  private async handleUnregisterDevice(token: string) {
    if (!confirm('Are you sure you want to unregister this device?')) {
      return;
    }

    const generation = this.generation;
    try {
      const data = await this.fetchData(
        `${REST_API_PREFIX}/notification-preferences/me/device/${encodeURIComponent(token)}`,
        {
          method: 'DELETE',
        }
      );

      if (generation !== this.generation) return;
      if (!data) {
        throw new Error('Failed to unregister device');
      }

      this.preferences = data;
      this.successMessage = 'Device unregistered successfully';
      setTimeout(() => (this.successMessage = ''), 3000);
    } catch (error: any) {
      if (generation !== this.generation) return;
      this.errorMessage = error.message || 'Failed to unregister device';
    }
  }

  private formatExpiry(seconds: number): string {
    const minutes = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${minutes}:${secs.toString().padStart(2, '0')}`;
  }

  render() {
    if (isNewConsole() && this.expired)
      return html`<p role="alert">Unavailable in this scope.</p>`;
    if (this.isLoading && isNewConsole())
      return html`<view-header headerText="Notifications"></view-header
        ><sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton>`;
    if (this.isLoading) {
      return html`
        <div class="loading">
          <sl-spinner style="font-size: 3rem;"></sl-spinner>
        </div>
      `;
    }

    return html`
      ${
        isNewConsole()
          ? html`<view-header headerText="Notifications">
              <p slot="description">
                Choose where to receive requests. Chat changes take effect
                separately.
                ${this.chatAvailable ? html`<a class="chat-shortcut" href=${consoleHref('/console/settings/chat')}>Chat connections</a>` : nothing}
              </p>
              <sl-button
                slot="main-column"
                size="small"
                variant="primary"
                ?loading=${this.isSaving}
                ?disabled=${!this.preferences || !Object.keys(this.pending).length}
                @click=${this.saveNotifications}
                >Save notifications</sl-button
              ></view-header
            >`
          : html`<div class="header">
              <h1>Notifications</h1>
              <p>Choose where to receive requests and test your connections.</p>
              ${this.chatAvailable ? html`<a href=${consoleHref('/console/settings/chat')}>Chat connections</a>` : ''}
            </div>`
      }
      ${
        this.successMessage
          ? html`
              <sl-alert variant="success" open closable>
                <sl-icon slot="icon" name="check-circle"></sl-icon>
                ${this.successMessage}
              </sl-alert>
            `
          : ''
      }
      ${
        this.errorMessage
          ? html`
              <sl-alert variant="danger" open closable>
                <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
                ${this.errorMessage}
              </sl-alert>
            `
          : ''
      }

      <div class="content">
        <sl-card>
          <h2 class="section-title">Channels</h2>
          ${
            isNewConsole()
              ? html`
                  <div class="preference-row">
                    <div>
                      <a href="/console/inbox">Inbox</a>
                      <div class="preference-description">
                        Check requests and notices here. Choose warning
                        recipients in
                        <a href="/console/spend/budgets">Budgets</a>.
                      </div>
                    </div>
                  </div>
                  <div class="preference-row">
                    <browser-alerts></browser-alerts>
                  </div>
                  ${Object.keys(this.pending).length ? html`<p role="status">Changes pending</p>` : ''}
                  ${!this.preferences ? html`<sl-button @click=${() => this.loadPreferences()}>Retry</sl-button>` : ''}
                `
              : html`<div class="preference-row">
                  <browser-alerts></browser-alerts>
                </div>`
          }

          <div class="preference-row">
            <div class="preference-label">
              <sl-switch
                class="preference-switch"
                ?checked=${this.emailOn}
                @sl-change=${this.handleToggleEmail}
                ?disabled=${this.isSaving || this.noMail}
                >Email notifications</sl-switch
              >
              <div class="preference-description">
                ${this.noMail ? 'This server cannot send email.' : 'Send requests to your account email.'}
              </div>
            </div>
            ${this.testButton('email', 'email', !!this.preferences && !this.noMail)}
          </div>

          ${this.loadingChat ? html`<sl-skeleton style="display:block;height:84px" aria-label="Loading chat connections"></sl-skeleton>` : nothing}
          ${this.chatAvailable && this.slackMissing ? this.renderSlackSetup() : nothing}
          ${
            isNewConsole() && this.chatAvailable && this.chatPager
              ? html`<p>
                    <a href="/console/settings/integrations/chat"
                      >Link an identity in Chat</a
                    >
                  </p>
                  ${settingsRows(this.chatPager, 'workspaces', '', (connection) => html`<div class="entry-body" tabindex="-1" data-row-focus>${this.renderChatPreference(connection)}</div>`)}`
              : ''
          }
          <div
            class="preference-row"
            style="margin-top: var(--sl-spacing-small);"
          >
            <div class="preference-label">
              <sl-switch
                class="preference-switch"
                ?checked=${this.pending.enable_mobile_push ?? this.preferences?.enable_mobile_push}
                @sl-change=${this.handleToggleMobilePush}
                ?disabled=${this.isSaving}
                >Mobile push notifications</sl-switch
              >
              <div class="preference-description">
                ${this.preferences?.mobile_device_tokens?.length ? 'Device connected. Test delivery to your devices.' : 'No device connected. Register a device below.'}
              </div>
            </div>
            ${this.testButton('mobile_push', 'push', !!this.preferences?.mobile_device_tokens?.length)}
          </div>
          ${this.endpoints.map(
            (hook, index) =>
              html`<div class="preference-row">
                <div class="preference-label">
                  <a href=${consoleHref('/console/settings/webhooks')}
                    >${hook.description || 'Webhook ' + (index + 1)}</a
                  >
                  <div class="preference-description">
                    ${!hook.active ? 'Off' : hook.consecutive_failures || hook.circuit_open ? 'Delivery failed' : hook.last_delivery_at ? 'Last delivery accepted' : 'No delivery yet'}
                  </div>
                </div>
                ${hook.source === 'approval_workflow' || hook.restricted_ci ? html`<span class="preference-description">Managed by the route</span>` : this.testButton('webhook', 'webhook', hook.active, hook)}
              </div>`
          )}
          ${!this.chatAvailable || this.chatPager ? nothing : this.chatConnections.map((connection) => this.renderChatPreference(connection))}
          ${
            this.chatError
              ? html`<div role="alert">
                  ${this.chatError}
                  <sl-button
                    size="small"
                    @click=${() => this.loadChatConnections()}
                    >Refresh chat connections</sl-button
                  >
                </div>`
              : ''
          }
          ${
            this.showStaggerToggle
              ? html`
                  <div
                    class="preference-row"
                    style="margin-top: var(--sl-spacing-small);"
                    data-testid="stagger-email-toggle"
                  >
                    <div class="preference-label">
                      <sl-switch
                        class="preference-switch"
                        ?checked=${(this.pending.stagger_email ?? this.preferences?.stagger_email) !== false}
                        @sl-change=${this.handleToggleStaggerEmail}
                        ?disabled=${this.isSaving}
                        >Quiet duplicate alerts</sl-switch
                      >
                      <div class="preference-description">
                        Give push or chat a head start. Email follows after up
                        to a minute unless your route sets another delay. An
                        answer stops later alerts.
                      </div>
                    </div>
                  </div>
                `
              : ''
          }
        </sl-card>

        ${
          this.canManageHooks
            ? html`<sl-card>
                <question-defaults-setting></question-defaults-setting>
                <approval-readiness compact></approval-readiness>
              </sl-card>`
            : nothing
        }
        ${isNewConsole() ? this.renderTestSendSection() : ''}
        <sl-card>
          ${
            isNewConsole()
              ? html`<details>
                  <summary>What this allows</summary>
                  <p>
                    A paired phone can receive approval alerts. Check lock
                    screen privacy on your device. Open the request and sign in
                    to decide. Delivery alone grants no permission.
                  </p>
                </details>`
              : ''
          }
          <div
            style="display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--sl-spacing-medium);"
          >
            <h2 class="section-title" style="margin: 0;">Devices</h2>
            <sl-button size="small" @click=${this.handleShowQRCode}>
              <sl-icon slot="prefix" name="qr-code"></sl-icon>
              Register device
            </sl-button>
          </div>

          ${
            this.preferences?.mobile_device_tokens &&
            this.preferences.mobile_device_tokens.length > 0
              ? html`
                  <div class="devices-list">
                    ${this.preferences.mobile_device_tokens.map(
                      (device) => html`
                        <div class="device-item">
                          <div class="device-info">
                            <div class="device-platform">
                              <sl-icon
                                name=${
                                  device.platform === 'ios'
                                    ? 'phone'
                                    : 'phone-fill'
                                }
                                style="font-size: 1.5rem;"
                              ></sl-icon>
                              <!-- A platform is a label, not a state:
                                   neutral, never a green or blue paint. -->
                              <sl-badge class="chip" pill variant="neutral">
                                ${device.platform === 'ios' ? 'iOS' : 'Android'}
                              </sl-badge>
                            </div>
                            <div class="device-details">
                              <div class="device-token">
                                ${isNewConsole() ? 'Paired' : device.token.substring(0, 20) + '...'}
                              </div>
                              <div class="device-date">
                                Registered ${relativeTime(device.registered_at)}
                              </div>
                            </div>
                          </div>
                          <!-- Outline: removing one device is not the loudest
                               thing on a settings page (DESIGN.md
                               "Destructive actions"). -->
                          <sl-button
                            size="small"
                            variant="danger"
                            outline
                            @click=${() =>
                              this.handleUnregisterDevice(device.token)}
                          >
                            <sl-icon slot="prefix" name="trash"></sl-icon>
                            Unregister
                          </sl-button>
                        </div>
                      `
                    )}
                  </div>
                `
              : html`
                  <div class="empty-state">
                    <sl-icon name="phone"></sl-icon>
                    <p>No mobile devices registered</p>
                    <p
                      style="font-size: var(--sl-font-size-small); margin-top: var(--sl-spacing-small);"
                    >
                      Scan a QR code with your mobile app to register your
                      device
                    </p>
                  </div>
                `
          }
        </sl-card>

        ${!isNewConsole() ? this.renderTestSendSection() : ''}

        <div class="app-store-links">
          <div class="hint">
            Get the mobile app to approve requests on the go.
          </div>
          <sl-button
            variant="default"
            href="https://apps.apple.com/app/preloop/id6757803021"
            target="_blank"
            rel="noopener noreferrer"
          >
            <sl-icon slot="prefix" name="apple"></sl-icon>
            App Store
          </sl-button>
          <sl-button
            variant="default"
            href="https://play.google.com/store/apps/details?id=ai.spacecode.preloop&pli=1"
            target="_blank"
            rel="noopener noreferrer"
          >
            <sl-icon slot="prefix" name="google-play"></sl-icon>
            Google Play
          </sl-button>
        </div>
      </div>

      <sl-dialog
        label="Register device"
        ?open=${this.showQRDialog}
        @sl-request-close=${this.handleCloseQRDialog}
        style="--width: 600px;"
      >
        ${
          this.qrCodeData
            ? html`
                <div class="qr-container">
                  <div class="qr-instructions">
                    <h4>Scan with your mobile app</h4>
                    <p>
                      Open the Preloop mobile app and scan this QR code to
                      register your device for push notifications.
                    </p>
                  </div>

                  <div class="qr-code-wrapper">
                    <sl-qr-code
                      value=${this.qrCodeData.qr_data}
                      size="300"
                    ></sl-qr-code>
                  </div>

                  <div class="qr-expiry">
                    <sl-icon name="clock"></sl-icon>
                    Expires in: ${this.formatExpiry(this.qrExpiry)}
                  </div>
                </div>
              `
            : html`<sl-spinner></sl-spinner>`
        }

        <sl-button slot="footer" @click=${this.handleCloseQRDialog}>
          Close
        </sl-button>
      </sl-dialog>
    `;
  }
}
