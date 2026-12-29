import { readPinOptions, pinControl } from '../../../components/pin-view';
import {
  consoleSessionReady,
  currentConsoleSession,
} from '../../../console-session';
import { hasPermission, ApiError } from '../../../api';
import { settingsPager, settingsRows } from './settings-list';
import type { ConsolePager } from '../../../console-paging';
import { settingsStyles, settingsBadge } from './settings-sections';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isNewConsole } from '../../../utils/console-preferences';
import { ConsoleStatus } from '../../../controllers/console-status';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '../../../components/view-header.ts';
import {
  createWebhookEndpoint,
  deleteWebhookEndpoint,
  getWebhookCatalogue,
  getWebhookDeliveries,
  getWebhookEndpoints,
  replayWebhookEvent,
  sendWebhookTest,
  updateWebhookEndpoint,
} from '../../../api';
import type {
  WebhookCatalogue,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEndpointCreated,
} from '../../../types';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import { consoleDialogStyles } from '../../../styles/console-dialog';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { formatLocalDateTime, formatRelativeTime } from '../../../utils/date';

/** Rows the approval-workflow shim owns are shown, but edited on the workflow. */
const SHIM_SOURCE = 'approval_workflow';

/**
 * A hook URL often carries its credential in the path or query (Slack,
 * Teams, Discord), so the list shows the origin and the last four
 * characters of the path and query only. An unparsable value is never
 * echoed: only its last four characters are shown.
 */
export function maskWebhookUrl(raw: string): string {
  const tail = (value: string) => value.slice(-4);
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    // Never echo what could not be parsed: it may be a bare secret.
    return raw ? `…${tail(raw)}` : raw;
  }
  const rest = `${url.pathname}${url.search}`;
  if (rest === '/' || rest === '') return url.origin;
  // The API already hid the address of an approval route.
  if (raw.endsWith('/••••••••')) return `${url.origin}/…`;
  // Any path or query may carry the credential; keep only the host and
  // the last four characters.
  return `${url.origin}/…${tail(rest)}`;
}

@customElement('webhooks-view')
export class WebhooksView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state()
  private endpoints: WebhookEndpoint[] = [];

  @state()
  private deliveries: WebhookDelivery[] = [];

  @state() private deliveryError = false;
  @state() private refreshingDeliveries = false;
  private deliveryRequest = 0;

  @state()
  private catalogue: WebhookCatalogue | null = null;

  @state()
  private loading = true;

  @state()
  private error: string | null = null;

  @state()
  private createOpen = false;

  @state()
  private createUrl = '';

  @state()
  private createDescription = '';

  @state()
  private createEventTypes: string[] = [];

  @state()
  private createError: string | null = null;

  @state()
  private creating = false;

  @state()
  private createdSecret: WebhookEndpointCreated | null = null;

  @state()
  private busyEndpointId: string | null = null;

  private directory?: ConsolePager<WebhookEndpoint>;
  private log?: ConsolePager<WebhookDelivery>;
  private attempts?: ConsolePager<WebhookDelivery>;
  private generation = 0;
  private release?: () => void;
  @state() private selected = '';
  @state() private failedOnly = false;
  @state() private replaying = '';
  @state() private unavailable = false;
  @state() private canManage = false;

  private clear = (): void => {
    this.generation++;
    this.release?.();
    this.directory?.disconnect();
    this.log?.disconnect();
    this.attempts?.disconnect();
    this.directory = this.log = this.attempts = undefined;
    this.catalogue = this.createdSecret = null;
    this.createOpen = this.creating = this.canManage = false;
    this.failedOnly = false;
    this.busyEndpointId = null;
    this.createEventTypes = [];
    this.createUrl =
      this.createDescription =
      this.filter =
      this.selected =
      this.replaying =
        '';
    this.createError = this.error = null;
    this.unavailable = true;
  };

  disconnectedCallback(): void {
    this.clear();
    super.disconnectedCallback();
  }

  private readEndpoints(): void {
    const session = currentConsoleSession();
    if (!session?.enabled) return;
    this.directory?.disconnect();
    this.directory = settingsPager<WebhookEndpoint, WebhookEndpoint[]>(
      session.cache,
      {
        path: '/event-webhooks/endpoints',
        resource: 'webhooks',
        filters: { q: this.filter.trim() },
        project: (rows) =>
          rows.map((row) => ({
            id: row.id,
            url: maskWebhookUrl(row.url),
            description: row.description,
            event_types: row.event_types,
            active: row.active,
            source: row.source,
            restricted_ci: row.restricted_ci,
            circuit_open: row.circuit_open,
            last_delivery_status: row.last_delivery_status,
            last_delivery_at: row.last_delivery_at,
            last_error: row.last_error,
            last_response_code: row.last_response_code,
            consecutive_failures: row.consecutive_failures,
            created_at: row.created_at,
            secret_hint: null,
            created_by_user_id: null,
          })),
        changed: () => this.requestUpdate(),
        missing: this.clear,
      }
    );
    void this.directory.refresh();
  }

  private history(endpoint = ''): ConsolePager<WebhookDelivery> | undefined {
    const session = currentConsoleSession();
    if (!session?.enabled) return;
    const filters: Record<string, string> = {};
    if (endpoint) filters.endpoint_id = endpoint;
    else if (this.failedOnly) filters.delivery_status = 'dead';
    const pager = settingsPager<WebhookDelivery, WebhookDelivery[]>(
      session.cache,
      {
        path: '/event-webhooks/deliveries',
        resource: 'webhook-deliveries',
        filters,
        project: (rows) => rows,
        changed: () => this.requestUpdate(),
        missing: this.clear,
      }
    );
    void pager.refresh();
    return pager;
  }

  private changed(): void {
    currentConsoleSession()?.cache.invalidate(
      'webhooks',
      'webhooks.count',
      'webhook-deliveries',
      'webhook-deliveries.count',
      'home'
    );
    void this.directory?.refresh();
    void this.log?.refresh();
    void this.attempts?.refresh();
  }

  connectedCallback() {
    super.connectedCallback();
    this.failedOnly = readPinOptions('webhooks').failed === '1';
    void this.load();
  }

  private async load() {
    const generation = this.generation;
    const session = await consoleSessionReady();
    if (generation !== this.generation || !this.isConnected) return;
    if (session?.enabled) {
      this.release?.();
      this.unavailable = false;
      this.release = session.cache.onDispose(this.clear);
      this.canManage = hasPermission(session.permissions, 'manage_policies');
      this.readEndpoints();
      this.log?.disconnect();
      this.log = this.history();
      this.error = null;
      try {
        const catalogue = await getWebhookCatalogue();
        if (generation === this.generation) this.catalogue = catalogue;
      } catch (error) {
        if (generation !== this.generation) return;
        if (error instanceof ApiError && [401, 403, 404].includes(error.status))
          this.clear();
        else this.error = 'Could not load event types.';
      }
      return;
    }
    if (isNewConsole()) return;
    this.loading = true;
    this.error = null;
    void this.refreshDeliveries();
    try {
      const [catalogue, endpoints] = await Promise.all([
        getWebhookCatalogue(),
        getWebhookEndpoints(),
      ]);
      this.catalogue = catalogue;
      this.endpoints = endpoints;
    } catch (err) {
      this.error =
        err instanceof Error ? err.message : 'Failed to load webhooks';
    } finally {
      this.loading = false;
    }
  }

  private async refreshDeliveries(): Promise<void> {
    const request = ++this.deliveryRequest;
    this.refreshingDeliveries = true;
    try {
      const deliveries = await getWebhookDeliveries({ limit: 20 });
      if (request !== this.deliveryRequest) return;
      this.deliveries = deliveries;
      this.deliveryError = false;
    } catch {
      if (request === this.deliveryRequest) this.deliveryError = true;
    } finally {
      if (request === this.deliveryRequest) this.refreshingDeliveries = false;
    }
  }

  private openCreate() {
    this.createUrl = '';
    this.createDescription = '';
    this.createEventTypes = [];
    this.createError = null;
    this.createOpen = true;
  }

  private toggleEventType(name: string, checked: boolean) {
    const next = new Set(this.createEventTypes);
    if (checked) {
      next.add(name);
    } else {
      next.delete(name);
    }
    this.createEventTypes = Array.from(next);
  }

  private async handleCreate() {
    const generation = this.generation;
    if (
      isNewConsole() &&
      (!this.canManage ||
        this.busyEndpointId ||
        this.creating ||
        this.replaying)
    )
      return;
    this.creating = true;
    this.createError = null;
    try {
      const created = await createWebhookEndpoint({
        url: this.createUrl.trim(),
        description: this.createDescription.trim() || null,
        event_types: this.createEventTypes,
      });
      if (generation !== this.generation) return;
      this.createOpen = false;
      // The secret is readable exactly once, so the dialog that shows it
      // opens before the list refresh that would otherwise steal focus.
      this.createdSecret = created;
      if (isNewConsole()) {
        this.changed();
        return;
      }
      const { secret: _secret, ...safe } = created;
      this.endpoints = [safe, ...this.endpoints];
    } catch (err) {
      if (generation !== this.generation) return;
      if (
        isNewConsole() &&
        err instanceof ApiError &&
        [401, 403].includes(err.status)
      ) {
        this.clear();
        return;
      }
      this.createError =
        err instanceof Error ? err.message : 'Failed to create the endpoint';
    } finally {
      if (generation === this.generation) this.creating = false;
    }
  }

  private async handleToggleActive(endpoint: WebhookEndpoint) {
    const generation = this.generation;
    if (
      isNewConsole() &&
      (!this.canManage ||
        this.busyEndpointId ||
        this.creating ||
        this.replaying)
    )
      return;
    this.busyEndpointId = endpoint.id;
    try {
      const updated = await updateWebhookEndpoint(endpoint.id, {
        active: !endpoint.active,
      });
      if (generation !== this.generation) return;
      if (isNewConsole()) {
        this.changed();
        return;
      }
      this.endpoints = this.endpoints.map((row) =>
        row.id === updated.id ? updated : row
      );
    } catch (err) {
      if (generation !== this.generation) return;
      if (
        isNewConsole() &&
        err instanceof ApiError &&
        [401, 403].includes(err.status)
      ) {
        this.clear();
        return;
      }
      showToast(
        err instanceof Error ? err.message : 'Failed to update the endpoint',
        'danger'
      );
    } finally {
      if (generation === this.generation) this.busyEndpointId = null;
    }
  }

  private async handleTest(endpoint: WebhookEndpoint) {
    const generation = this.generation;
    if (
      isNewConsole() &&
      (!this.canManage ||
        this.busyEndpointId ||
        this.creating ||
        this.replaying)
    )
      return;
    if (endpoint.restricted_ci === true) return;
    this.busyEndpointId = endpoint.id;
    try {
      await sendWebhookTest(endpoint.id);
      if (generation !== this.generation) return;
      // Queued, not delivered: the worker posts it on its next pass, so the
      // toast says what actually happened.
      showToast(
        'Test event queued. It appears below once attempted.',
        'success'
      );
      if (isNewConsole()) this.changed();
      else await this.refreshDeliveries();
    } catch (err) {
      if (generation !== this.generation) return;
      if (
        isNewConsole() &&
        err instanceof ApiError &&
        [401, 403].includes(err.status)
      ) {
        this.clear();
        return;
      }
      showToast(
        err instanceof Error ? err.message : 'Failed to queue the test event',
        'danger'
      );
    } finally {
      if (generation === this.generation) this.busyEndpointId = null;
    }
  }

  private async handleDelete(endpoint: WebhookEndpoint) {
    const generation = this.generation;
    if (
      isNewConsole() &&
      (!this.canManage ||
        this.busyEndpointId ||
        this.creating ||
        this.replaying)
    )
      return;
    const confirmed = await confirmDialog({
      title: 'Delete webhook endpoint',
      message: `Delete ${maskWebhookUrl(endpoint.url)}?`,
      detail:
        'Events stop being sent to it immediately and its delivery history is removed. This cannot be undone.',
      confirmLabel: 'Delete endpoint',
      variant: 'danger',
    });
    if (!confirmed || generation !== this.generation) {
      return;
    }
    this.busyEndpointId = endpoint.id;
    try {
      await deleteWebhookEndpoint(endpoint.id);
      if (generation !== this.generation) return;
      if (isNewConsole()) {
        this.selected = '';
        this.attempts?.disconnect();
        this.attempts = undefined;
        this.changed();
        return;
      }
      this.endpoints = this.endpoints.filter((row) => row.id !== endpoint.id);
      await this.refreshDeliveries();
    } catch (err) {
      if (generation !== this.generation) return;
      if (
        isNewConsole() &&
        err instanceof ApiError &&
        [401, 403].includes(err.status)
      ) {
        this.clear();
        return;
      }
      showToast(
        err instanceof Error ? err.message : 'Failed to delete the endpoint',
        'danger'
      );
    } finally {
      if (generation === this.generation) this.busyEndpointId = null;
    }
  }

  private async handleReplay(delivery: WebhookDelivery) {
    const generation = this.generation;
    if (
      isNewConsole() &&
      (!this.canManage ||
        this.busyEndpointId ||
        this.creating ||
        this.replaying)
    )
      return;
    if (isNewConsole() && delivery.status !== 'dead') return;
    this.replaying = delivery.id;
    try {
      await replayWebhookEvent(delivery.event_id);
      if (generation !== this.generation) return;
      showToast('Event re-queued.', 'success');
      if (isNewConsole()) this.changed();
      else await this.refreshDeliveries();
    } catch (err) {
      if (generation !== this.generation) return;
      if (
        isNewConsole() &&
        err instanceof ApiError &&
        [401, 403].includes(err.status)
      ) {
        this.clear();
        return;
      }
      showToast(
        err instanceof Error ? err.message : 'Failed to replay the event',
        'danger'
      );
    } finally {
      if (generation === this.generation) this.replaying = '';
    }
  }

  /** An endpoint's state in one chip, worst news first. */
  private endpointState(endpoint: WebhookEndpoint): {
    label: string;
    variant: 'neutral' | 'success' | 'warning' | 'danger';
  } {
    if (!endpoint.active) {
      return { label: 'Paused', variant: 'neutral' };
    }
    if (endpoint.circuit_open) {
      return { label: 'Circuit open', variant: 'warning' };
    }
    if (endpoint.last_delivery_status === 'dead') {
      return { label: 'Failing', variant: 'danger' };
    }
    if (endpoint.last_delivery_status === 'delivered') {
      return { label: 'Delivering', variant: 'success' };
    }
    return { label: 'No traffic yet', variant: 'neutral' };
  }

  private deliveryVariant(
    status: string
  ): 'neutral' | 'success' | 'warning' | 'danger' {
    if (status === 'delivered') return 'success';
    if (status === 'dead') return 'danger';
    return 'neutral';
  }

  private renderEndpointRow(endpoint: WebhookEndpoint) {
    const state = this.endpointState(endpoint);
    const managed = endpoint.source === SHIM_SOURCE;
    const restricted = endpoint.restricted_ci === true;
    const busy = this.busyEndpointId === endpoint.id;
    return html`
      <tr>
        <td>
          <div class="url" title=${maskWebhookUrl(endpoint.url)}>
            ${maskWebhookUrl(endpoint.url)}
          </div>
          ${
            endpoint.description
              ? html`<div class="muted">${endpoint.description}</div>`
              : nothing
          }
          ${
            managed
              ? html`<div class="muted">
                  Managed by an approval route. Edit it there.
                </div>`
              : nothing
          }
          ${
            restricted
              ? html`<div class="muted">
                  CI completion callback. The event filter is fixed; synthetic
                  tests are unavailable.
                </div>`
              : nothing
          }
        </td>
        <td>
          ${
            endpoint.event_types.length === 0
              ? html`<span class="muted">All events</span>`
              : html`<div class="filters">
                  ${endpoint.event_types.map(
                    (name) =>
                      html`<sl-badge class="chip" pill>${name}</sl-badge>`
                  )}
                </div>`
          }
        </td>
        <td>
          <sl-badge class="chip" pill variant=${state.variant}
            >${state.label}</sl-badge
          >
          ${
            endpoint.last_error
              ? html`<div class="muted" title=${endpoint.last_error}>
                  ${endpoint.last_error}
                </div>`
              : nothing
          }
        </td>
        <td class="muted">
          ${
            endpoint.last_delivery_at
              ? html`<span
                  title=${formatLocalDateTime(endpoint.last_delivery_at)}
                  >${formatRelativeTime(endpoint.last_delivery_at)}</span
                >`
              : '-'
          }
        </td>
        <td class="actions">
          ${
            managed
              ? nothing
              : html`
                  <sl-button
                    size="small"
                    ?loading=${busy}
                    ?disabled=${restricted}
                    @click=${() => this.handleTest(endpoint)}
                    >Send test</sl-button
                  >
                  <sl-button
                    size="small"
                    ?loading=${busy}
                    @click=${() => this.handleToggleActive(endpoint)}
                    >${endpoint.active ? 'Pause' : 'Resume'}</sl-button
                  >
                  <sl-button
                    class="danger-action"
                    size="small"
                    variant="danger"
                    outline
                    ?loading=${busy}
                    @click=${() => this.handleDelete(endpoint)}
                    >Delete</sl-button
                  >
                `
          }
        </td>
      </tr>
    `;
  }

  private renderCreateDialog() {
    return html`
      <sl-dialog
        label="Add webhook endpoint"
        ?open=${this.createOpen}
        @sl-after-hide=${(e: Event) => {
          // Nested Shoelace parts emit their own sl-after-hide.
          if (e.target === e.currentTarget) this.createOpen = false;
        }}
      >
        <div class="form">
          <sl-input
            label="Endpoint URL"
            placeholder="https://collector.example.com/preloop"
            .value=${this.createUrl}
            @sl-input=${(e: Event) =>
              (this.createUrl = (e.target as HTMLInputElement).value)}
          ></sl-input>
          <sl-input
            label="Description"
            placeholder="SIEM"
            .value=${this.createDescription}
            @sl-input=${(e: Event) =>
              (this.createDescription = (e.target as HTMLInputElement).value)}
          ></sl-input>
          <div>
            <div class="field-label">Events</div>
            <div class="muted">Select none to receive every event.</div>
            <div class="events">
              ${(this.catalogue?.event_types ?? []).map(
                (item) => html`
                  <sl-checkbox
                    ?checked=${this.createEventTypes.includes(item.name)}
                    @sl-change=${(e: Event) =>
                      this.toggleEventType(
                        item.name,
                        (e.target as HTMLInputElement).checked
                      )}
                  >
                    <span class="event-name">${item.name}</span>
                    <div class="muted">${item.description}</div>
                  </sl-checkbox>
                `
              )}
            </div>
          </div>
          ${
            isNewConsole()
              ? html`<div>
                  <strong>What this allows</strong>
                  <p>
                    ${this.createUrl ? maskWebhookUrl(this.createUrl) : 'The destination'}
                    receives
                    ${this.createEventTypes.length ? this.createEventTypes.join(', ') : 'all events'}.
                    ${this.createEventTypes.length ? 'Other events are excluded.' : ''}
                    Treat payloads as sensitive. No test will be sent
                    automatically.
                  </p>
                </div>`
              : nothing
          }
          ${
            this.createError
              ? html`<sl-alert
                  variant="danger"
                  open
                  role="alert"
                  class="create-error"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  ${this.createError}
                </sl-alert>`
              : nothing
          }
        </div>
        <sl-button slot="footer" @click=${() => (this.createOpen = false)}
          >Cancel</sl-button
        >
        <sl-button
          slot="footer"
          variant="primary"
          ?loading=${this.creating}
          ?disabled=${!this.createUrl.trim()}
          @click=${this.handleCreate}
          >${isNewConsole() ? 'Add webhook' : 'Add endpoint'}</sl-button
        >
      </sl-dialog>
    `;
  }

  /**
   * The secret is shown once and cannot be read back, so a stray Esc or a
   * click on the overlay must not dismiss it: only Done (or the explicit
   * close button) does.
   */
  private guardSecretClose = (event: CustomEvent<{ source?: string }>) => {
    if (event.target !== event.currentTarget) return;
    if (event.detail?.source !== 'close-button') {
      event.preventDefault();
    }
  };

  private renderSecretDialog() {
    const created = this.createdSecret;
    if (!created) {
      return nothing;
    }
    return html`
      <sl-dialog
        label="Signing secret"
        open
        class="secret-dialog"
        @sl-request-close=${this.guardSecretClose}
        @sl-after-hide=${(e: Event) => {
          // The copy button's tooltip emits its own sl-after-hide, which
          // must not close the only view of the secret.
          if (e.target === e.currentTarget) this.createdSecret = null;
        }}
      >
        <p>
          Store this now. It is shown once and cannot be read back; losing it
          means registering a new endpoint.
        </p>
        <div class="secret">
          <code>${created.secret}</code>
          <sl-copy-button value=${created.secret}></sl-copy-button>
        </div>
        <p class="muted">
          Requests carry
          <code
            >${this.catalogue?.signature_header ?? 'X-Preloop-Signature'}</code
          >
          as <code>t=&lt;unix seconds&gt;,v1=&lt;hex hmac&gt;</code> over
          <code>timestamp + "." + body</code>. Verification samples are in the
          webhooks guide.
        </p>
        <sl-button
          slot="footer"
          variant="primary"
          @click=${() => (this.createdSecret = null)}
          >Done</sl-button
        >
      </sl-dialog>
    `;
  }

  @state() private filter = '';

  private renderAttempt(item: WebhookDelivery) {
    return html`<div class="entry-body" tabindex="-1" data-row-focus>
      <strong>${item.event_type}</strong> · ${item.event_id.slice(0, 8)}…
      ${settingsBadge(item.status === 'dead' ? 'Failed' : item.status, this.deliveryVariant(item.status))}
      <span class="muted" title=${formatLocalDateTime(item.occurred_at)}
        >${formatRelativeTime(item.occurred_at)}</span
      >
      <p>
        ${item.attempt_count}
        ${item.attempt_count === 1 ? 'attempt' : 'attempts'} ·
        ${item.response_status ?? 'Waiting'}
        ${item.status === 'pending' && item.next_attempt_at ? ' · Next attempt ' + formatLocalDateTime(item.next_attempt_at) : nothing}
        ${item.last_error}
      </p>
      ${
        this.canManage && item.status === 'dead'
          ? html`<sl-button
              size="small"
              ?disabled=${!!this.replaying || !!this.busyEndpointId}
              @click=${() => this.handleReplay(item)}
              >Replay</sl-button
            >`
          : nothing
      }
    </div>`;
  }

  private renderEndpoint(row: WebhookEndpoint) {
    const state = this.endpointState(row);
    const busy = !!this.busyEndpointId || !!this.replaying;
    return html`<details
      .open=${this.selected === row.id}
      @toggle=${(event: Event) => {
        const open = (event.target as HTMLDetailsElement).open;
        if (!open && this.selected !== row.id) return;
        if (open && this.selected === row.id) return;
        this.attempts?.disconnect();
        this.selected = open ? row.id : '';
        this.attempts = open ? this.history(row.id) : undefined;
      }}
    >
      <summary class="entry">
        <strong>${row.url}</strong>
        ${settingsBadge(state.label, state.variant)}
        <small
          >${row.event_types.length ? row.event_types.length + (row.event_types.length === 1 ? ' event' : ' events') : 'All events'}
          ·
          ${row.last_delivery_at ? formatRelativeTime(row.last_delivery_at) : 'Waiting'}</small
        >
      </summary>
      ${
        this.selected === row.id
          ? html`<div class="entry-body">
              ${row.description ? html`<p>${row.description}</p>` : nothing}
              ${row.last_response_code || row.last_error ? html`<p>Last response · ${row.last_response_code ?? 'Waiting'} ${row.last_error}</p>` : nothing}
              <p>${row.event_types.join(' · ') || 'All events'}</p>
              ${
                row.source === SHIM_SOURCE
                  ? html`<p>Managed by an approval route. Edit it there.</p>`
                  : !this.canManage
                    ? nothing
                    : html` ${row.restricted_ci ? html`<p>CI completion callback. The event filter is fixed and tests are unavailable.</p>` : nothing}
                        <sl-button
                          size="small"
                          ?disabled=${busy || row.restricted_ci}
                          @click=${() => this.handleTest(row)}
                          >Send test</sl-button
                        >
                        <sl-button
                          size="small"
                          ?disabled=${busy}
                          @click=${() => this.handleToggleActive(row)}
                          >${row.active ? 'Pause' : 'Resume'}</sl-button
                        >`
              }
              ${settingsRows(this.attempts, 'delivery attempts', 'No deliveries yet.', (item) => this.renderAttempt(item))}
              ${this.canManage && row.source !== SHIM_SOURCE ? html`<sl-button size="small" variant="danger" outline ?disabled=${busy} @click=${() => this.handleDelete(row)}>Delete</sl-button>` : nothing}
            </div>`
          : nothing
      }
    </details>`;
  }

  private search(value: string): void {
    this.filter = value;
    this.selected = '';
    this.attempts?.disconnect();
    this.attempts = undefined;
    this.readEndpoints();
  }

  private renderEndpoints() {
    if (this.unavailable)
      return html`<p role="alert">Webhooks are unavailable in this scope.</p>`;
    return html`
      ${this.error ? html`<p role="alert">${this.error} <sl-button size="small" @click=${this.load}>Retry</sl-button></p>` : nothing}
      <div class="settings-controls">
        <input
          type="search"
          aria-label="Find a webhook"
          placeholder="Endpoint, state or event"
          maxlength="200"
          .value=${this.filter}
          @input=${(event: Event) => this.search((event.target as HTMLInputElement).value)}
        />
        ${this.filter ? html`<sl-button size="small" @click=${() => this.search('')}>Clear filters</sl-button>` : nothing}
      </div>
      ${settingsRows(this.directory, 'endpoints', this.filter ? 'No matching endpoints.' : 'No endpoints yet. Add a webhook to receive events.', (row) => this.renderEndpoint(row))}
      ${this.directory?.ready || this.directory?.pageFailed ? this.renderHistory() : nothing}
    `;
  }

  /** Drawn once the list above has its height, so it never jumps. */
  private renderHistory() {
    return html`
      <div class="settings-controls">
        <h2 class="section-title">Delivery history</h2>
        <label
          ><input
            type="checkbox"
            .checked=${this.failedOnly}
            @change=${() => {
              this.failedOnly = !this.failedOnly;
              this.log?.disconnect();
              this.log = this.history();
            }}
          />
          Failed only</label
        >
        ${pinControl('webhooks', { failed: this.failedOnly ? '1' : '' })}
        <sl-button size="small" @click=${() => this.changed()}
          >Refresh</sl-button
        >
      </div>
      ${settingsRows(this.log, 'deliveries', this.failedOnly ? 'No failed deliveries.' : 'No deliveries yet.', (row) => this.renderAttempt(row))}
    `;
  }

  private renderDeliveries() {
    if (this.deliveryError) {
      return html`<sl-alert variant="warning" open role="alert">
        Delivery history unavailable. Endpoint settings are still available.
        <sl-button
          size="small"
          ?loading=${this.refreshingDeliveries}
          @click=${this.refreshDeliveries}
          >Retry deliveries</sl-button
        >
      </sl-alert>`;
    }
    if (this.refreshingDeliveries && !this.deliveries.length) {
      return html`<p role="status">Loading deliveries…</p>`;
    }
    if (this.deliveries.length === 0) {
      return html`<p class="empty-state">
        ${
          this.endpoints.some((endpoint) => endpoint.last_delivery_at)
            ? 'No recent deliveries in the log. Each endpoint above shows when it last received an event.'
            : 'No deliveries yet. Events appear here as they are sent.'
        }
      </p>`;
    }
    return html`
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Event</th>
              <th>Status</th>
              <th>Attempts</th>
              <th>Response</th>
              <th>Occurred</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            ${this.deliveries.map(
              (delivery) => html`
                <tr>
                  <td>
                    ${delivery.event_type}
                    <div class="muted">${delivery.event_id.slice(0, 8)}…</div>
                  </td>
                  <td>
                    <sl-badge
                      class="chip"
                      pill
                      variant=${this.deliveryVariant(delivery.status)}
                      >${delivery.status}</sl-badge
                    >
                    ${
                      delivery.last_error
                        ? html`<div class="muted" title=${delivery.last_error}>
                            ${delivery.last_error}
                          </div>`
                        : nothing
                    }
                  </td>
                  <td class="num">${delivery.attempt_count}</td>
                  <td class="num">${delivery.response_status ?? '-'}</td>
                  <td class="muted">
                    <span title=${formatLocalDateTime(delivery.occurred_at)}
                      >${formatRelativeTime(delivery.occurred_at)}</span
                    >
                  </td>
                  <td class="actions">
                    ${
                      delivery.status === 'dead'
                        ? html`<sl-button
                            size="small"
                            @click=${() => this.handleReplay(delivery)}
                            >Replay</sl-button
                          >`
                        : nothing
                    }
                  </td>
                </tr>
              `
            )}
          </tbody>
        </table>
      </div>
    `;
  }

  render() {
    return html`
      <view-header
        headerText="Webhooks"
        description="Signed events Preloop sends to your systems."
      >
        ${
          !isNewConsole() || this.canManage
            ? html`<sl-button
                ?disabled=${isNewConsole() && !this.catalogue}
                slot="main-column"
                variant="primary"
                size="small"
                @click=${this.openCreate}
                >${isNewConsole() ? 'Add webhook' : 'Add endpoint'}</sl-button
              >`
            : nothing
        }
      </view-header>
      ${
        isNewConsole()
          ? this.renderEndpoints()
          : this.loading
            ? html`<sl-spinner></sl-spinner>`
            : this.error
              ? html`<sl-alert
                  variant="danger"
                  open
                  role="alert"
                  class="load-error"
                >
                  <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                  <strong>Could not load webhooks</strong><br />
                  ${this.error}
                  <div class="load-error-actions">
                    <sl-button size="small" @click=${() => void this.load()}
                      >Try again</sl-button
                    >
                  </div>
                </sl-alert>`
              : html`
                  ${
                    this.endpoints.length === 0
                      ? html`<p class="empty-state">
                          No endpoints yet. Add one to receive approval, rule,
                          session, budget and flow events.
                        </p>`
                      : html`
                          <div class="table-scroll">
                            <table>
                              <thead>
                                <tr>
                                  <th>Endpoint</th>
                                  <th>Events</th>
                                  <th>State</th>
                                  <th>Last delivery</th>
                                  <th></th>
                                </tr>
                              </thead>
                              <tbody>
                                ${this.endpoints.map((endpoint) =>
                                  this.renderEndpointRow(endpoint)
                                )}
                              </tbody>
                            </table>
                          </div>
                        `
                  }
                  <h2 class="section-title">Recent deliveries</h2>
                  ${this.renderDeliveries()}
                `
      }
      ${this.renderCreateDialog()} ${this.renderSecretDialog()}
    `;
  }

  static styles = [
    settingsStyles,
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      consoleDialogStyles,
      css`
        :host {
          display: block;
          font-size: var(--console-text-body);
        }
        .muted {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        table {
          width: 100%;
          border-collapse: collapse;
        }
        th,
        td {
          text-align: left;
          padding: 8px 10px;
          border-bottom: 1px solid var(--console-hairline);
          vertical-align: top;
        }
        th {
          font-size: var(--console-text-meta);
          font-weight: 600;
          color: var(--console-meta-color);
        }
        td.num {
          text-align: right;
          font-variant-numeric: tabular-nums;
        }
        td.actions {
          text-align: right;
          white-space: nowrap;
        }
        /* Delete sits last, after a gap, so it is never the button next to the
         one an operator meant to press. */
        .danger-action {
          margin-left: var(--sl-spacing-large);
        }
        .url {
          overflow: hidden;
          text-overflow: ellipsis;
          max-width: 28rem;
          white-space: nowrap;
        }
        .filters {
          display: flex;
          flex-wrap: wrap;
          gap: 4px;
        }
        .section-title {
          font-size: var(--console-text-card-title);
          font-weight: 600;
          margin: var(--sl-spacing-x-large) 0 var(--sl-spacing-small);
        }
        .settings-controls .section-title {
          margin: 0;
        }
        settings-window + .settings-controls {
          margin-top: var(--sl-spacing-large);
        }
        .settings-controls label {
          display: inline-flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          cursor: pointer;
        }
        .settings-controls input[type='checkbox'] {
          min-height: auto;
          margin: 0;
        }
        @media (max-width: 767px), (pointer: coarse) {
          .settings-controls label,
          .settings-controls sl-button::part(base),
          sl-button[slot='main-column']::part(base) {
            min-height: 44px;
          }
        }
        .form {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-medium);
        }
        .field-label {
          font-size: var(--console-text-meta);
          font-weight: 600;
        }
        .events {
          display: flex;
          flex-direction: column;
          gap: var(--sl-spacing-x-small);
          margin-top: var(--sl-spacing-x-small);
        }
        .event-name {
          font-weight: 500;
        }
        .load-error-actions {
          margin-top: var(--sl-spacing-small);
        }
        .secret {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          background: var(--console-page);
          padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
          border-radius: var(--sl-border-radius-medium);
          word-break: break-all;
        }
        @media (max-width: 640px) {
          .url {
            max-width: 12rem;
          }
        }
      `,
    ],
  ];
}
