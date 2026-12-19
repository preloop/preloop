import { settingsPager } from './settings-list';
import type { ConsolePager } from '../../../console-paging';
import {
  currentConsoleSession,
  consoleSessionReady,
} from '../../../console-session';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { isNewConsole } from '../../../utils/console-preferences';
import { consoleHref } from '../../../console-route-aliases';
import '../../../components/claude-org-seats';
import {
  deliveryOptions,
  deliveryPreview,
  deviceTable,
} from './claude-org-delivery';
import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import '@shoelace-style/shoelace/dist/components/details/details.js';
import '../../../components/view-header';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { ConsoleStatus } from '../../../controllers/console-status';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import { formatLocalDateTime } from '../../../utils/date';
import { relativeTime } from '../../../utils/relative-time';
import { downloadText } from '../../../utils/records-format';
import {
  ClaudeOrgApiError,
  CONNECTED_ELSEWHERE,
  claudeOrgApi,
  parseClaudeOrgId,
  parseDomains,
} from '../../../services/claude-org-api';
import type {
  ClaudeOrgConnection,
  ClaudeOrgConnectionUpdate,
  ClaudeOrgDevice,
  ClaudeOrgDevicePage,
  KeyAction,
  DeviceAction,
  ClaudeOrgManagedSettings,
  ClaudeOrgSeat,
} from '../../../services/claude-org-api';

const ADMIN_ONLY = 'Only account admins can manage Claude organizations.';
/** Where the admin pastes the JSON; the same path Extension enforcement names. */
const CLAUDE_ADMIN_URL = 'https://claude.ai/admin-settings/claude-code';
const BAD_ORG_ID =
  'Enter the organization UUID, for example 1b2c3d4e-0000-4000-8000-000000000000. You can paste the claude.ai admin URL or the Organization line from Claude Code /status.';

function errorText(error: unknown, fallback: string): string {
  if (error instanceof ClaudeOrgApiError && error.status === 403)
    return ADMIN_ONLY;
  if (!(error instanceof Error) || !error.message) return fallback;
  // Pydantic prefixes validator messages; the admin needs the sentence.
  if (/must be a UUID/i.test(error.message)) return BAD_ORG_ID;
  return error.message.replace(/^Value error,\s*/i, '');
}

@customElement('claude-organization-view')
export class ClaudeOrganizationView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private connections: ClaudeOrgConnection[] = [];
  @state() private loading = true;
  @state() private busy = false;
  @state() private denied = false;
  @state() private error = '';
  @state() private formError = '';
  /** Set when the organization is connected in another account. */
  @state() private transferWarning = '';
  @state() private name = '';
  @state() private orgId = '';
  @state() private domains = '';
  @state() private selectedId = '';
  @state() private settings: ClaudeOrgManagedSettings | null = null;
  @state() private settingsError = '';
  @state() private seats: ClaudeOrgSeat[] | null = null;
  @state() private seatsError = '';
  @state() private devices: ClaudeOrgDevicePage | null = null;
  @state() private devicesError = '';
  @state() private showKey = false;
  private generation = 0;
  private settingsRequest = 0;
  private deviceRequest = 0;
  private seatRequest = 0;
  private seatPager?: ConsolePager<ClaudeOrgSeat & { id: string }>;

  private release?: () => void;
  @state() private failed = false;

  private clearScope = (): void => {
    this.generation++;
    this.deviceRequest++;
    this.settingsRequest++;
    this.seatRequest++;
    this.seatPager?.disconnect();
    this.seatPager = undefined;
    this.connections = [];
    this.settings = this.devices = this.seats = null;
    this.name = this.orgId = this.domains = this.selectedId = '';
    this.error = this.formError = this.transferWarning = '';
    this.settingsError = this.seatsError = this.devicesError = '';
    this.showKey = this.busy = this.loading = this.failed = false;
    this.denied = true;
  };

  async connectedCallback(): Promise<void> {
    super.connectedCallback();
    const generation = this.generation;
    const session = await consoleSessionReady();
    if (!this.isConnected || generation !== this.generation) return;
    if (session?.enabled)
      this.release = session.cache.onDispose(this.clearScope);
    void this.load();
  }

  disconnectedCallback() {
    this.release?.();
    this.clearScope();
    super.disconnectedCallback();
  }

  private async load() {
    const generation = this.generation;
    this.failed = false;
    this.loading = true;
    this.error = '';
    try {
      const rows = await claudeOrgApi.list();
      if (generation !== this.generation) return;
      this.connections = rows;
      this.denied = false;
      const keep = rows.find((row) => row.id === this.selectedId);
      if (!keep) {
        this.selectedId = '';
        this.settings = null;
        if (rows.length) void this.select(rows[0].id);
      }
    } catch (error) {
      if (generation !== this.generation) return;
      if (isNewConsole()) {
        this.clearScope();
        this.denied = false;
        this.failed = true;
      }
      if (error instanceof ClaudeOrgApiError && error.status === 403) {
        this.denied = true;
      } else {
        this.error = errorText(error, 'Unable to load Claude organizations.');
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private async select(connectionId: string) {
    this.seatPager?.disconnect();
    this.seatPager = undefined;
    this.selectedId = connectionId;
    this.showKey = false;
    this.settings = null;
    this.devices = null;
    this.devicesError = '';
    this.error = '';
    void this.loadSeats(connectionId);
    await this.loadSettings(connectionId);
    if (this.settingsFor(connectionId)?.composed_settings)
      void this.loadDevices(0);
  }

  private settingsFor(id: string): ClaudeOrgManagedSettings | null {
    return this.selectedId === id ? this.settings : null;
  }

  private async loadSettings(connectionId: string): Promise<void> {
    const request = ++this.settingsRequest;
    const generation = this.generation;
    this.settingsError = '';
    try {
      const result = await claudeOrgApi.managedSettings(connectionId);
      if (
        request === this.settingsRequest &&
        generation === this.generation &&
        connectionId === this.selectedId
      )
        this.settings = result;
    } catch (error) {
      if (
        request === this.settingsRequest &&
        generation === this.generation &&
        connectionId === this.selectedId
      ) {
        this.settings = null;
        this.settingsError = errorText(
          error,
          'Unable to load the managed settings.'
        );
      }
    }
  }

  private async loadDevices(offset: number): Promise<void> {
    const id = this.selectedId;
    const request = ++this.deviceRequest;
    this.devicesError = '';
    try {
      const page = await claudeOrgApi.devices(id, offset);
      if (
        request === this.deviceRequest &&
        id === this.selectedId &&
        this.isConnected
      )
        this.devices = page;
    } catch (error) {
      if (request === this.deviceRequest && id === this.selectedId)
        this.devicesError = errorText(error, 'Unable to load devices.');
    }
  }

  private async change(
    operation?: (id: string) => Promise<unknown>
  ): Promise<void> {
    if (this.busy) return;
    const id = this.selectedId;
    this.busy = true;
    this.error = '';
    try {
      await operation?.(id);
      if (id === this.selectedId && this.isConnected) {
        this.showKey = false;
        await Promise.all([
          this.loadSettings(id),
          this.loadDevices(this.devices?.offset ?? 0),
          this.loadSeats(id),
        ]);
      }
    } catch (error) {
      if (id === this.selectedId)
        this.error = errorText(error, 'Unable to update this organization.');
    } finally {
      this.busy = false;
    }
  }

  private async saveChoices(changes: ClaudeOrgConnectionUpdate): Promise<void> {
    const connection = this.connections.find(
      (row) => row.id === this.selectedId
    );
    if (
      changes.discovery_enabled &&
      !connection?.discovery_enabled &&
      connection?.bootstrap_mode === 'auto' &&
      !this.settings?.enrollment_key_created_at
    ) {
      changes = {
        ...changes,
        bootstrap_mode: this.settings?.initial_bootstrap_mode ?? 'offer',
      };
    }
    await this.change(async (id) => {
      const updated = await claudeOrgApi.update(id, changes);
      this.connections = this.connections.map((row) =>
        row.id === id ? updated : row
      );
    });
  }

  private async copyBlock(): Promise<void> {
    const settings = this.settings;
    const id = this.selectedId;
    if (!settings?.composed_settings || !settings.revision) return;
    try {
      await navigator.clipboard.writeText(
        JSON.stringify(settings.composed_settings, null, 2)
      );
    } catch {
      showToast(
        'Copy failed. Show the enrollment key and copy the JSON by hand.',
        'danger'
      );
      return;
    }
    showToast('Managed settings copied.', 'success');
    if (this.selectedId === id)
      await this.saveChoices({ block_copied_revision: settings.revision });
  }

  private async confirmAction(
    action: KeyAction | DeviceAction | 'offboard-all',
    device?: ClaudeOrgDevice
  ): Promise<void> {
    const generation = this.generation;
    const id = this.selectedId;
    const connection = this.connections.find((row) => row.id === id);
    if (!connection) return;
    const subject =
      device?.device_label ||
      device?.seat_email ||
      (device ? 'this device' : connection.name);
    const prompts = {
      rotate: [
        'Rotate enrollment key',
        'The previous key can enroll devices for 7 days. Paste the new block during that overlap.',
      ],
      revoke: [
        'Revoke enrollment key',
        'New device enrollment stops immediately. Existing enrolled devices keep their credentials.',
      ],
      verify: [
        'Verify device',
        'Confirm that the reported seat belongs to this device.',
      ],
      reject: [
        'Reject device',
        'Its device token stops working and it cannot claim another.',
      ],
      offboard: [
        'Offboard device',
        'The device will be asked to remove its Preloop agent at its next contact.',
      ],
      'offboard-all': [
        'Offboard all devices',
        'Every device in this organization will be asked to remove its Preloop agent at its next contact.',
      ],
    };
    const [title, detail] = prompts[action];
    if (
      !(await confirmDialog({
        title,
        message: `${title} for ${subject}?`,
        detail,
        variant: action === 'verify' ? 'primary' : 'danger',
        confirmLabel: title,
      })) ||
      generation !== this.generation ||
      id !== this.selectedId
    )
      return;
    await this.change(() => {
      if (action === 'rotate' || action === 'revoke')
        return claudeOrgApi.keyAction(id, action);
      if (action === 'offboard-all') return claudeOrgApi.offboardAll(id);
      return claudeOrgApi.deviceAction(id, device!.id, action);
    });
  }

  /** Seats seen through a connection: the proof the pasted block works. */
  private async loadSeats(connectionId: string) {
    const request = ++this.seatRequest;
    const generation = this.generation;
    this.seats = null;
    this.seatsError = '';
    const session = currentConsoleSession();
    if (session?.enabled) {
      this.seatPager ??= settingsPager<
        ClaudeOrgSeat & { id: string },
        (ClaudeOrgSeat & { id: string })[]
      >(session.cache, {
        path:
          '/account/claude-org-connections/' +
          encodeURIComponent(connectionId) +
          '/seats',
        resource: 'organization-seats',
        scope: connectionId,
        project: (rows) => rows,
        changed: () => this.requestUpdate(),
        missing: () => {
          this.seatPager?.disconnect();
          this.seatPager = undefined;
          this.seatsError = 'Seats are unavailable for this organization.';
        },
      });
      await this.seatPager.refresh();
      return;
    }
    try {
      const rows = await claudeOrgApi.seats(connectionId);
      if (
        request !== this.seatRequest ||
        generation !== this.generation ||
        this.selectedId !== connectionId
      )
        return;
      this.seats = rows;
    } catch (error) {
      if (
        request === this.seatRequest &&
        generation === this.generation &&
        this.selectedId === connectionId
      )
        this.seatsError = errorText(error, 'Unable to load the seats.');
    }
  }

  private async connect(event: Event, transfer = false) {
    event.preventDefault();
    const generation = this.generation;
    this.formError = '';
    this.transferWarning = '';
    const name = this.name.trim();
    if (!name || !this.orgId.trim()) {
      this.formError = 'Enter a name and a Claude organization ID.';
      return;
    }
    const orgId = parseClaudeOrgId(this.orgId);
    if (!orgId) {
      this.formError = BAD_ORG_ID;
      return;
    }
    const domains = parseDomains(this.domains);
    this.busy = true;
    try {
      const created = await claudeOrgApi.create({
        name,
        claude_organization_uuid: orgId,
        ...(domains.length ? { allowed_email_domains: domains } : {}),
        ...(transfer ? { transfer: true } : {}),
      });
      if (generation !== this.generation) return;
      this.connections = [...this.connections, created];
      this.name = '';
      this.orgId = '';
      this.domains = '';
      void this.select(created.id);
    } catch (error) {
      if (generation !== this.generation) return;
      if (
        error instanceof ClaudeOrgApiError &&
        error.code === CONNECTED_ELSEWHERE
      )
        this.transferWarning = error.message;
      else
        this.formError = errorText(
          error,
          'Unable to connect this organization.'
        );
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async toggle(connection: ClaudeOrgConnection) {
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const updated = await claudeOrgApi.update(connection.id, {
        enabled: !connection.enabled,
      });
      if (generation !== this.generation) return;
      this.connections = this.connections.map((row) =>
        row.id === updated.id ? updated : row
      );
      if (this.selectedId === updated.id) await this.select(updated.id);
    } catch (error) {
      if (generation === this.generation)
        this.error = errorText(error, 'Unable to update this connection.');
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async disconnect(connection: ClaudeOrgConnection): Promise<void> {
    const generation = this.generation;
    const confirmed = await confirmDialog({
      title: 'Disconnect Claude organization',
      message: `Disconnect ${connection.name}?`,
      detail:
        'Seats in this organization stop routing through Preloop. Remove the managed settings in claude.ai too.',
      confirmLabel: 'Disconnect',
      variant: 'danger',
    });
    if (!confirmed || generation !== this.generation) return;
    this.busy = true;
    this.error = '';
    try {
      await claudeOrgApi.remove(connection.id);
      if (generation !== this.generation) return;
      this.connections = this.connections.filter(
        (row) => row.id !== connection.id
      );
      if (this.selectedId === connection.id) {
        this.selectedId = '';
        this.settings = null;
        this.seats = null;
        this.seatPager?.disconnect();
        this.seatPager = undefined;
        // The remaining organization's setup must stay reachable: with one
        // left there is no Show setup button to pick it.
        if (this.connections.length) void this.select(this.connections[0].id);
      }
    } catch (error) {
      if (generation === this.generation)
        this.error = errorText(
          error,
          'Unable to disconnect this organization.'
        );
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async copy(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      showToast(`${label} copied.`, 'success');
    } catch {
      showToast('Copy failed. Select the text and copy it by hand.', 'danger');
    }
  }

  private orgIdHelp() {
    const raw = this.orgId.trim();
    const parsed = parseClaudeOrgId(raw);
    if (raw && parsed && parsed !== raw.toLowerCase())
      return `Using ${parsed}.`;
    if (raw && !parsed) return 'No organization UUID found in this text yet.';
    return 'Paste the UUID, the claude.ai admin URL, or the Organization line from Claude Code /status.';
  }

  private renderForm() {
    return html`<form
      aria-label="Connect a Claude organization"
      @submit=${this.connect}
    >
      <sl-input
        label="Name"
        name="name"
        placeholder="Example Team"
        .value=${this.name}
        @sl-input=${(e: Event) => {
          this.name = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      <sl-input
        label="Claude organization ID"
        name="claude_organization_uuid"
        placeholder="00000000-0000-0000-0000-000000000000"
        help-text=${this.orgIdHelp()}
        data-field="org-id"
        .value=${this.orgId}
        @sl-input=${(e: Event) => {
          this.orgId = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      <sl-input
        label="Allowed email domains (optional)"
        name="allowed_email_domains"
        placeholder="example.com, example.org"
        help-text="Comma separated. Leave empty to accept every seat in the organization."
        .value=${this.domains}
        @sl-input=${(e: Event) => {
          this.domains = (e.target as HTMLInputElement).value;
        }}
      ></sl-input>
      ${
        this.formError
          ? html`<p role="alert" class="form-error">${this.formError}</p>`
          : nothing
      }
      ${
        this.transferWarning
          ? html`<sl-alert variant="warning" open data-transfer-warning>
              <sl-icon slot="icon" name="exclamation-triangle"></sl-icon>
              <p>${this.transferWarning}</p>
              <sl-button
                size="small"
                variant="warning"
                data-action="connect-transfer"
                ?disabled=${this.busy}
                @click=${(e: Event) => this.connect(e, true)}
                >Connect anyway</sl-button
              >
            </sl-alert>`
          : nothing
      }
      <sl-button
        type="submit"
        variant="primary"
        data-action="connect"
        ?loading=${this.busy}
        ?disabled=${this.busy}
        >${isNewConsole() ? 'Connect organization' : 'Connect'}</sl-button
      >
    </form>`;
  }

  /** One-line status: what the seats have done, or that none has yet. */
  private seatSummary(connection: ClaudeOrgConnection) {
    const count = connection.seat_count;
    if (count === undefined) return nothing;
    if (!count)
      return html`<span class="meta" data-seat-summary
        >No seat has routed yet</span
      >`;
    return html`<span class="meta" data-seat-summary
      >${count} ${count === 1 ? 'seat' : 'seats'}
      routed${
        connection.last_seat_at
          ? html` · last
              <time
                datetime=${connection.last_seat_at}
                title=${formatLocalDateTime(connection.last_seat_at)}
                >${relativeTime(connection.last_seat_at)}</time
              >`
          : nothing
      }</span
    >`;
  }

  /**
   * Seats the block's hooks reported without the plugin (issue #2872): a
   * read-only plugins directory is not governed until the image changes.
   */
  private pluginMissing(connection: ClaudeOrgConnection) {
    const readOnly = connection.plugin_read_only_seats ?? 0;
    const pending = connection.plugin_not_installed_seats ?? 0;
    if (!readOnly && !pending) return nothing;
    const seats = (n: number) => `${n} ${n === 1 ? 'seat' : 'seats'}`;
    return html`${
      readOnly
        ? html`<p class="warning" role="status" data-plugin-read-only>
            ${seats(readOnly)}: plugin could not install (read-only
            <code>~/.claude/plugins</code>). Extensions on
            ${readOnly === 1 ? 'it are' : 'them are'} not checked. Make the
            directory writable, bake the plugin into the image, or use the
            Preloop CLI.
            <a
              href="https://docs.preloop.ai/guide/clients/sandboxed-agents/"
              target="_blank"
              >How</a
            >
          </p>`
        : nothing
    }${
      pending
        ? html`<span class="meta" data-plugin-not-installed
            >${seats(pending)} started a session before the plugin was installed
            (for example a fresh container)</span
          >`
        : nothing
    }`;
  }

  private renderConnection(connection: ClaudeOrgConnection) {
    const selected = connection.id === this.selectedId;
    const details = html`<div class="row">
        <div class="info">
          <strong>${connection.name}</strong>
          <span class="meta"
            >Organization <code>${connection.claude_organization_uuid}</code> ·
            ${
              connection.allowed_email_domains.length
                ? `Domains: ${connection.allowed_email_domains.join(', ')}`
                : 'All email domains'
            }</span
          >
          ${this.seatSummary(connection)} ${this.pluginMissing(connection)}
        </div>
        <div class="actions">
          <sl-switch
            data-action="toggle"
            ?checked=${connection.enabled}
            ?disabled=${this.busy}
            @sl-change=${() => this.toggle(connection)}
            >Enabled</sl-switch
          >
          ${
            this.connections.length > 1 && !selected
              ? html`<sl-button
                  size="small"
                  data-action="select"
                  @click=${() => this.select(connection.id)}
                  >Show setup</sl-button
                >`
              : nothing
          }
          <sl-button
            class="destructive"
            size="small"
            variant="danger"
            outline
            data-action="disconnect"
            ?disabled=${this.busy}
            @click=${() => this.disconnect(connection)}
            >Disconnect</sl-button
          >
        </div>
      </div>
      ${
        connection.failure_count
          ? html`<div class="routing-failure">
              <sl-badge pill variant="danger"
                >${connection.failure_count} routing
                ${connection.failure_count === 1 ? 'failure' : 'failures'}</sl-badge
              >
              ${
                connection.last_error_at
                  ? html`<time class="meta" datetime=${connection.last_error_at}
                      >${formatLocalDateTime(connection.last_error_at)}</time
                    >`
                  : nothing
              }
              ${this.renderLastError(connection)}
            </div>`
          : nothing
      } `;
    return html`<li
      class=${selected ? 'selected' : ''}
      data-connection=${connection.id}
    >
      ${
        isNewConsole()
          ? html`<details>
              <summary>
                ${connection.name} ·
                ${connection.enabled ? 'Enabled' : 'Paused'} ·
                ${connection.failure_count || 0} routing failures
              </summary>
              ${details}
            </details>`
          : details
      }
    </li>`;
  }

  /** Status, type, upstream message and whether the failure passes. */
  private renderLastError(connection: ClaudeOrgConnection) {
    const status = connection.last_error_status_code;
    const kind = connection.last_error_type;
    const transient = connection.last_error_transient;
    const facts = [
      status ? `HTTP ${status}` : null,
      kind && kind !== connection.last_error ? kind : null,
    ].filter(Boolean);
    return html`<p class="meta">
        Last
        error${facts.length ? html` · <code>${facts.join(' · ')}</code>` : nothing}
        ${
          transient === true
            ? html`<sl-badge pill variant="neutral" data-transient="true"
                >Transient</sl-badge
              >`
            : transient === false
              ? html`<sl-badge pill variant="warning" data-transient="false"
                  >Needs action</sl-badge
                >`
              : nothing
        }
      </p>
      <p class="error-text">
        ${
          status
            ? `${transient ? 'Upstream message' : 'Message'}: ${connection.last_error || 'none'}`
            : connection.last_error || 'Routing request failed.'
        }
      </p>
      ${
        transient === true
          ? html`<p class="meta" data-testid="transient-note">
              A rate limit, overload or dropped connection that passes on its
              own; Claude Code retries it. Nothing to change unless it keeps
              happening.
            </p>`
          : nothing
      }`;
  }

  private renderSettingsBlock(
    label: string,
    block: string,
    settings: Record<string, unknown>,
    description: string
  ) {
    const text = JSON.stringify(settings, null, 2);
    return html`<div class="block">
      <div class="code-head">
        <div>
          <h4>${label}</h4>
          <p class="meta">${description}</p>
        </div>
        <sl-button
          size="small"
          data-action=${`copy-${block}`}
          aria-label=${`Copy ${label}`}
          @click=${() => this.copy(text, label)}
          >Copy</sl-button
        >
      </div>
      <pre data-block=${block}><code>${text}</code></pre>
    </div>`;
  }

  private renderStepHead(step: number, title: string) {
    return html`<h3 class="step">
      <span class="step-number" aria-hidden="true">${step}</span>${title}
    </h3>`;
  }

  private renderHooks() {
    const hooks = JSON.stringify(this.settings?.hooks_block, null, 2);
    return html`<sl-details data-hooks summary="Optional: approval hooks">
      <p class="warning">
        Hooks need a Preloop credential on each device. Without one, they deny
        tool calls.
      </p>
      <div class="code-head">
        <sl-button
          size="small"
          data-action="copy-hooks"
          @click=${() => this.copy(hooks, 'Approval hooks')}
          >Copy</sl-button
        >
      </div>
      <pre data-block="hooks"><code>${hooks}</code></pre>
    </sl-details>`;
  }

  private renderSettings() {
    if (!this.selectedId) return nothing;
    const connection = this.connections.find(
      (row) => row.id === this.selectedId
    );
    if (
      connection &&
      (this.settings?.composed_settings ||
        (connection.block_sections && this.settingsError))
    ) {
      return html`<section class="settings" aria-label="Managed settings">
        ${this.renderStepHead(2, 'Choose what to deliver, then paste one block')}
        <p>
          As an organization owner, open
          <a href=${CLAUDE_ADMIN_URL} target="_blank" rel="noopener"
            >Claude Code › Managed settings</a
          >
          in claude.ai. This block replaces the whole configuration. Merge any
          keys you added yourself before saving.
        </p>
        ${deliveryOptions(connection, (changes) => void this.saveChoices(changes), this.busy)}
        ${
          this.settingsError
            ? html`<p role="alert">${this.settingsError}</p>
                <sl-button
                  size="small"
                  @click=${() => this.select(connection.id)}
                  >Retry</sl-button
                >`
            : nothing
        }
        ${
          this.settings
            ? deliveryPreview(
                this.settings,
                this.showKey,
                this.busy,
                () => {
                  this.showKey = !this.showKey;
                },
                () => void this.copyBlock(),
                (action) => void this.confirmAction(action)
              )
            : nothing
        }
        ${
          this.settings && !connection.block_sections?.includes('discovery')
            ? html`<sl-details data-hooks summary="Optional: approval hooks">
                <p class="warning">
                  Hooks need a Preloop credential on each device. Without one,
                  they deny tool calls. Merge these keys into your existing
                  block if you use credentialed hooks.
                </p>
                <sl-button
                  size="small"
                  data-download-hooks
                  @click=${() => downloadText('preloop-approval-hooks.json', JSON.stringify(this.settings!.hooks_block, null, 2))}
                  >Download approval hooks</sl-button
                >
              </sl-details>`
            : nothing
        }
      </section>`;
    }
    if (this.settingsError)
      return html`<p role="alert">${this.settingsError}</p>`;
    if (!this.settings)
      return html`<p role="status">Loading managed settings…</p>`;
    return html`<section aria-label="Managed settings" class="settings">
      ${this.renderStepHead(2, 'Paste one block into claude.ai')}
      <ol class="how">
        <li>
          Sign in to claude.ai as an organization owner and open
          <a href=${CLAUDE_ADMIN_URL} target="_blank" rel="noopener"
            >Organization settings › Claude Code › Managed settings</a
          >.
        </li>
        <li>
          Copy the tool governance block below, merge it with any settings
          already there, and save. Start here.
        </li>
      </ol>
      ${this.renderSettingsBlock(
        'Tool governance only',
        'tool-governance',
        this.settings.tool_governance_settings,
        'Delivers the Preloop MCP server to every seat. Model traffic keeps going straight to Anthropic, and Claude Code keeps fetching your organization’s policy.'
      )}
      <div class="routing-step" data-step="model-routing">
        <h4>Optional second step: model routing</h4>
        <p class="warning" data-testid="routing-policy-warning">
          With routing on, Claude Code stops fetching your organization’s own
          policy from claude.ai: <code>/status</code> on a seat shows
          “Organization policy: not fetched with a custom ANTHROPIC_BASE_URL”.
          Controls set at the organization level in claude.ai stop applying to
          routed seats. Managed settings pasted here still apply.
        </p>
        <sl-details summary="Show the routing block">
          ${this.renderSettingsBlock(
            'Tool governance and model routing',
            'managed',
            this.settings.managed_settings,
            'Replaces the block above. Also sends each seat’s model traffic through Preloop, for usage and budgets per person. Seats keep their own Claude subscription.'
          )}
        </sl-details>
      </div>
      ${
        this.settings.notes.length
          ? html`<ul class="notes">
              ${this.settings.notes.map(
                (note) => html`<li class="meta">${note}</li>`
              )}
            </ul>`
          : nothing
      }
      ${this.renderHooks()}
    </section>`;
  }

  private renderSeats() {
    if (!this.selectedId || !this.settings) return nothing;
    const seats = this.seats;
    return html`<section aria-label="Check that it took effect" class="verify">
      ${this.renderStepHead(3, 'Check that it took effect')}
      <p class="meta">
        Each member restarts Claude Code and accepts the managed settings prompt
        once. To use Preloop tools, they sign in to Preloop from
        <code>/mcp</code>, so each one needs a Preloop login:
        <a href=${consoleHref('/console/settings/invitations')}>invite them</a>.
        In Claude Code, <code>/status</code> lists “Enterprise managed settings
        (remote)” when the block arrived; exporting a custom
        <code>ANTHROPIC_BASE_URL</code> in the shell stops that fetch.
        <a
          href="https://code.claude.com/docs/en/server-managed-settings"
          target="_blank"
          rel="noopener"
          >Claude Code documentation</a
        >
      </p>
      <claude-org-seats
        .connection=${this.connections.find((row) => row.id === this.selectedId)}
        .seats=${this.seatPager?.rows ?? seats}
        .pager=${this.seatPager}
        .loadError=${this.seatsError}
        @connection-updated=${(event: CustomEvent<ClaudeOrgConnection>) => {
          this.connections = this.connections.map((row) =>
            row.id === event.detail.id ? event.detail : row
          );
        }}
      ></claude-org-seats>
      <p class="meta">
        A claimed identity comes from the device. A matching routed session or
        an admin can verify it.
      </p>
      ${
        this.settings.composed_settings
          ? html`<div class="code-head">
                <h4>Devices</h4>
                <sl-button
                  size="small"
                  data-refresh-devices
                  ?disabled=${this.busy}
                  @click=${() => this.change()}
                  >Refresh</sl-button
                >
              </div>
              ${
                this.devicesError
                  ? html`<p role="alert">${this.devicesError}</p>`
                  : deviceTable(
                      this.devices,
                      this.settings.revision,
                      this.busy,
                      (action, device) =>
                        void this.confirmAction(action, device),
                      (offset) => void this.loadDevices(offset)
                    )
              }
              <a href=${consoleHref('/console/settings/compliance')}
                >See extensions on Compliance</a
              >
              <p class="meta">
                Seats that sign in with an API key, a cloud provider or their
                own base URL do not receive organization settings. Onboard those
                with the CLI.
              </p>`
          : html`<p class="meta">
              Governing Claude Code’s built-in tools and listing extensions on
              Compliance still need the Preloop CLI on each device.
            </p>`
      }
    </section>`;
  }

  private renderBody() {
    const connected = this.connections.length > 0;
    return html`
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      ${
        isNewConsole()
          ? html`<details class="card">
              <summary>What this allows</summary>
              <p>
                Organization settings apply after a managed device enrolls.
                Seats using their own provider need separate setup. Check
                observed device and seat activity before assuming coverage.
                Sign-in, tool approvals and model limits still apply.
              </p>
              <a href="/console/agents">Open agents for individual setup</a>
            </details>`
          : nothing
      }
      <section class="card" aria-label="Connected organizations">
        ${this.renderStepHead(
          1,
          connected
            ? 'Connected organization'
            : 'Connect your Claude organization'
        )}
        ${
          connected
            ? html`<ul class="connections">
                ${this.connections.map((row) => this.renderConnection(row))}
              </ul>`
            : html`<p class="meta">
                  After setup, restart Claude Code, accept the managed settings
                  prompt and run <code>/status</code>. Look for “Enterprise
                  managed settings (remote)”. If model routing is enabled, check
                  seat activity here after a request to verify routing.
                </p>
                ${this.renderForm()}`
        }
      </section>
      ${
        connected
          ? html`<div class="card">${this.renderSettings()}</div>
              ${
                this.settings
                  ? html`<div class="card">${this.renderSeats()}</div>`
                  : nothing
              }
              <sl-details
                class="card add-another"
                summary="Connect another organization"
                ?open=${!!this.formError || !!this.transferWarning}
                >${this.renderForm()}</sl-details
              >`
          : nothing
      }
    `;
  }

  render() {
    return html`<view-header
        headerText="Claude organization"
        description=${isNewConsole() ? 'Connect managed devices and check which seats have reported activity.' : 'Route every seat of a Claude Team or Enterprise organization through Preloop with one block pasted into claude.ai. Nothing is installed on developers’ machines, and each seat keeps its own Claude subscription.'}
      ></view-header>
      <div class="column-layout">
        <div class="main-column">
          ${
            this.loading
              ? isNewConsole()
                ? html`<div role="status" aria-label="Loading settings">
                    <sl-skeleton></sl-skeleton><sl-skeleton></sl-skeleton
                    ><sl-skeleton></sl-skeleton>
                  </div>`
                : html`<p role="status">Loading Claude organizations…</p>`
              : isNewConsole() && this.failed && !this.denied
                ? html`<p role="alert">Could not load managed organizations.</p>
                    <sl-button @click=${this.load}>Retry</sl-button>
                    <a href="/console/agents"
                      >Open agents for individual setup</a
                    >`
                : this.denied
                  ? html`<p role="alert" data-state="denied">
                      ${ADMIN_ONLY}
                      ${isNewConsole() ? html`<a href="/console/agents">Open agents for individual setup</a>` : nothing}
                    </p>`
                  : this.renderBody()
          }
        </div>
      </div>`;
  }

  static styles = [
    css`
      ${unsafeCSS(consoleStyles)}
    `,
    css`
      :host {
        display: block;
      }
      .main-column {
        max-width: var(--console-page-max-width);
        min-width: 0;
      }
      .card {
        display: block;
        background: var(--console-surface);
        border: var(--console-card-border, none);
        border-radius: var(
          --console-card-radius,
          var(--sl-border-radius-large)
        );
        box-shadow: var(--console-card-shadow, none);
        padding: var(--sl-spacing-large);
      }
      sl-details.card {
        padding: 0;
      }
      sl-details.card::part(base) {
        background: transparent;
        border: none;
      }
      h3.step {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        font-size: var(--console-text-card-title);
        font-weight: 600;
        margin: 0 0 var(--sl-spacing-medium);
      }
      .step-number {
        display: inline-grid;
        place-items: center;
        width: 22px;
        height: 22px;
        border-radius: 50%;
        font-size: 12px;
        background: color-mix(
          in srgb,
          var(--sl-color-primary-500) 16%,
          transparent
        );
        color: var(--sl-color-primary-800);
      }
      h4 {
        margin: 0;
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      sl-input {
        margin-bottom: var(--sl-spacing-medium);
      }
      .meta {
        color: var(--console-meta-color, var(--sl-color-neutral-600));
        font-size: var(--console-text-meta);
      }
      p.meta {
        margin: var(--sl-spacing-2x-small) 0 var(--sl-spacing-small);
      }
      a {
        color: var(--console-link-color);
      }
      .connections {
        list-style: none;
        padding: 0;
        margin: 0;
      }
      .connections li + li {
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-medium);
      }
      .row {
        display: flex;
        justify-content: space-between;
        gap: var(--sl-spacing-medium);
        flex-wrap: wrap;
      }
      .info {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-2x-small);
        min-width: 0;
      }
      .actions,
      .code-head {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
        flex-wrap: wrap;
      }
      /* Destructive actions sit last, apart from the everyday ones. */
      .actions .destructive {
        margin-inline-start: var(--sl-spacing-large);
      }
      .code-head {
        justify-content: space-between;
        align-items: flex-start;
        flex-wrap: nowrap;
        margin-bottom: var(--sl-spacing-x-small);
      }
      .block {
        margin-top: var(--sl-spacing-large);
      }
      .how {
        margin: 0;
        padding-inline-start: 1.2em;
      }
      .how li + li {
        margin-top: var(--sl-spacing-2x-small);
      }
      .routing-failure {
        margin-top: var(--sl-spacing-small);
        overflow-wrap: anywhere;
      }
      .routing-failure time {
        margin-inline-start: var(--sl-spacing-small);
      }
      .routing-failure p {
        margin: var(--sl-spacing-2x-small) 0 0;
      }
      .error-text {
        color: var(--sl-color-neutral-600);
        font-size: var(--console-text-meta);
      }
      /* A copyable block is the one box allowed inside a card. Long values
         (the signed routing header) wrap instead of running off the edge. */
      pre {
        background: var(--console-page);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        font-size: var(--console-text-meta);
        margin: 0;
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      code {
        overflow-wrap: anywhere;
      }
      .notes {
        margin: var(--sl-spacing-medium) 0;
        padding-inline-start: 1.2em;
      }
      .verify table {
        margin: var(--sl-spacing-small) 0;
      }
      .empty-state {
        padding: var(--sl-spacing-large) 0;
        text-align: center;
        color: var(--console-meta-color);
      }
      .delivery-options,
      .discovery-options fieldset {
        border: 0;
        padding: 0;
        margin: var(--sl-spacing-medium) 0;
      }
      .delivery-options label {
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-small);
        cursor: pointer;
        padding: 3px 0;
      }
      .delivery-options > label,
      .discovery-options legend {
        font-weight: 600;
      }
      .delivery-options input {
        accent-color: var(--sl-color-primary-600);
      }
      .delivery-options p {
        margin: 0 0 var(--sl-spacing-medium) 1.8rem;
      }
      .discovery-options {
        border-inline-start: 2px solid var(--sl-color-neutral-300);
        margin: 0 0 1rem 0.5rem;
        padding-inline-start: 1rem;
      }
      .discovery-options fieldset:first-child {
        margin-top: 0;
      }
      .stale {
        border-inline-start: 3px solid var(--sl-color-warning-600);
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        background: var(--sl-color-warning-50);
      }
      .device-scroll {
        overflow-x: auto;
      }
      .device-scroll :is(td, th) {
        padding: var(--sl-spacing-small);
        vertical-align: top;
      }
      .device-scroll td {
        min-width: 4rem;
      }
      .device-scroll td:last-child {
        width: 6rem;
      }
      .key-actions {
        margin: var(--sl-spacing-medium) 0;
      }
      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
      }
      .warning {
        color: var(--sl-color-warning-800);
      }
      .routing-step {
        margin-top: var(--sl-spacing-large);
      }
      .routing-step h4 {
        margin: 0 0 var(--sl-spacing-x-small);
      }
      [role='alert'] {
        color: var(--sl-color-danger-700);
      }
      @media (max-width: 640px) {
        .hide-narrow {
          display: none;
        }
        .actions .destructive {
          margin-inline-start: 0;
        }
      }
    `,
  ];
}
