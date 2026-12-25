import {
  currentConsoleSession,
  consoleSessionResolving,
  consoleSessionReady,
} from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { keyed } from 'lit/directives/keyed.js';
import '../../../components/device-evidence';
import '../device-page';
import { deviceTab, type DeviceTab } from '../device-routes';
import { Router } from '../../../router';
import { consoleHref } from '../../../console-route-aliases';
import { claimedBadge } from '../../../utils/claimed-identity';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import type { TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '../../../components/view-header';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import {
  shortHash,
  complianceHref,
  detailStyles,
  factList,
  stateChip,
  stateRank,
  when,
} from '../../../components/compliance-detail-parts';
import { displayName } from '../../../components/extension-decision';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { agentLabel, extensionKindLabel } from '../../../compliance-api';
import {
  DEVICE_LABEL_MAX_LENGTH,
  NotFoundError,
  deleteDiscoveryDevice,
  deviceContext,
  deviceName,
  extensionHref,
  getDiscoveryDevice,
  personHref,
  setDeviceLabel,
  type CodexManagedPolicy,
  type DiscoveryDevice,
} from '../../../discovery-devices-api';
import {
  extensionAccess,
  extensionScopeLabel,
  allPages,
  getExtensions,
  type ExtensionFilters,
  type ExtensionPage,
  type InstalledExtension,
} from '../../../extension-inventory-api';
import {
  fleetAccess,
  fleetHref,
  osLabel,
  type FleetFinding,
} from '../../../device-fleet-api';
import { request } from '../../../components/tool-directory';

export interface DeviceDetailDeps {
  device: (fingerprint: string) => Promise<DiscoveryDevice>;
  extensions: (filters: ExtensionFilters) => Promise<ExtensionPage>;
  access: () => Promise<{ view: boolean; manage: boolean }>;
  fleet: () => Promise<{ view: boolean; manage?: boolean }>;
  /** Fleet findings on one machine; rejects with the HTTP status. */
  findings?: (
    fingerprint: string,
    signal?: AbortSignal
  ) => Promise<FleetFinding[]>;
  deleteDevice: (fingerprint: string) => Promise<void>;
  setLabel: (
    fingerprint: string,
    label: string | null
  ) => Promise<DiscoveryDevice>;
}

export const DEFAULT_DEVICE_DETAIL_DEPS: DeviceDetailDeps = {
  device: (fp) => getDiscoveryDevice(fp),
  extensions: getExtensions,
  access: extensionAccess,
  fleet: fleetAccess,
  findings: async (fp, signal) =>
    (
      await request<{ device: { findings: FleetFinding[] } }>(
        '/fleet/device-fleet/detail?device_key=' +
          encodeURIComponent('fp:' + fp),
        { signal }
      )
    ).device.findings,
  setLabel: setDeviceLabel,
  deleteDevice: deleteDiscoveryDevice,
};

const CODEX_POLICY_SOURCES: Record<
  CodexManagedPolicy['sources'][number],
  string
> = {
  system_requirements: 'System requirements',
  system_config: 'System config',
  system_hooks: 'System hooks',
  legacy_managed_config: 'Legacy managed config',
  mdm_requirements: 'MDM requirements',
  mdm_config: 'MDM config',
};

const CODEX_POLICY_BLOCKS: Record<
  CodexManagedPolicy['blocks'][number],
  string
> = {
  'mcp_servers.allowlist': 'MCP allowlist',
  allow_managed_hooks_only: 'Managed hooks only',
  'features.hooks_off': 'Hooks off',
  'features.plugins_off': 'Plugins off',
  'marketplaces.restricted': 'Marketplaces restricted',
  'model_provider.enforced': 'Model provider enforced',
};

const CODEX_POLICY_PROVIDER = {
  preloop: 'yes',
  other: 'other provider',
  none: 'no',
};

function renderCodexPolicy(policies: CodexManagedPolicy[]): TemplateResult {
  return html`<div class="meta" data-testid="codex-managed-policy">
    ${
      policies.length
        ? policies.map(
            (policy) =>
              html`<div>
                Managed policy · Sources:
                ${policy.sources.map((source) => CODEX_POLICY_SOURCES[source]).join(', ') || 'none found'}
                · Blocks:
                ${policy.blocks.map((block) => CODEX_POLICY_BLOCKS[block]).join(', ') || 'none in the layers read'}
                · Routed through Preloop by policy:
                ${CODEX_POLICY_PROVIDER[policy.provider]}
                ${policy.incomplete ? ' · Inspection incomplete' : nothing}
              </div>`
          )
        : html`<div>Managed policy · Awaiting a policy report</div>`
    }
    <div>Workspace (cloud) policy is not inspected on the device</div>
  </div>`;
}

/** Extensions on one device, needs-decision first, then by name. */
export function sortDeviceExtensions(
  rows: InstalledExtension[]
): InstalledExtension[] {
  return [...rows].sort(
    (a, b) =>
      stateRank(a.effective_state ?? a.approval_state) -
        stateRank(b.effective_state ?? b.approval_state) ||
      displayName(a).localeCompare(displayName(b))
  );
}

/**
 * One device that reports discovery: what it is, who uses it, which agents
 * and extensions it carries. Core; the fleet page is linked when available.
 */
@customElement('compliance-device-view')
export class ComplianceDeviceView extends LitElement {
  @property({ type: Object }) location?: {
    params?: { fingerprint?: string };
    search?: string;
  };
  @property({ attribute: false }) deps: DeviceDetailDeps =
    DEFAULT_DEVICE_DETAIL_DEPS;

  @state() private fingerprint = '';
  @state() private status: 'loading' | 'ready' | 'not_found' | 'error' =
    'loading';
  @state() private device: DiscoveryDevice | null = null;
  @state() private extensions: InstalledExtension[] | null = null;
  /** The extension list stopped at the page cap. */
  @state() private extensionsPartial = false;
  @state() private canManage = false;
  @state() private fleetView = false;
  @state() private editingLabel = false;
  @state() private labelDraft = '';
  @state() private saving = false;
  private generation = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    detailStyles,
    css`
      .delete-device {
        align-self: flex-start;
        justify-self: start;
        margin-top: var(--sl-spacing-large);
      }
      .fingerprint {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        overflow-wrap: anywhere;
      }
      sl-input {
        max-width: 24rem;
      }
    `,
  ];

  /**
   * The destination's search, from the router. During a same-path visit the
   * window still shows the previous URL when onBeforeEnter runs.
   */
  private routeSearch = '';
  /** The finding a classic fleet link selected, shown on the Findings tab. */
  @state() private finding = '';

  onBeforeEnter(location: {
    params?: { fingerprint?: string };
    search?: string;
  }): void {
    const next = location.params?.fingerprint ?? '';
    const search = location.search ?? window.location.search;
    if (next === this.fingerprint && search === this.routeSearch) return;
    const reload = next !== this.fingerprint || !this.newPage(search);
    this.fingerprint = next;
    this.routeSearch = search;
    this.tab = deviceTab(search);
    this.finding = new URLSearchParams(search).get('finding') ?? '';
    if (this.isConnected && (reload || !this.redesigned)) void this.load();
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (!this.fingerprint)
      this.fingerprint = this.location?.params?.fingerprint ?? '';
    if (!this.routeSearch)
      this.routeSearch = this.location?.search ?? window.location.search;
    this.tab = deviceTab(this.routeSearch);
    this.finding = new URLSearchParams(this.routeSearch).get('finding') ?? '';
    void this.load();
  }

  disconnectedCallback(): void {
    this.generation += 1;
    super.disconnectedCallback();
  }

  /** The rebuilt page, behind the per-person switch; ?classic=1 keeps today's. */
  @state() private redesigned = false;
  @state() private tab: DeviceTab = 'agents';
  private newPage(search = this.routeSearch): boolean {
    return (
      !!currentConsoleSession()?.enabled &&
      isNewConsole() &&
      new URLSearchParams(search).get('classic') !== '1'
    );
  }
  private async load(): Promise<void> {
    if (consoleSessionResolving()) await consoleSessionReady();
    if (!this.isConnected) return;
    this.redesigned = this.newPage();
    if (this.redesigned) {
      this.generation++;
      return;
    }
    const generation = ++this.generation;
    const fp = this.fingerprint;
    if (!fp) {
      this.status = 'not_found';
      return;
    }
    this.status = 'loading';
    const deps = this.deps;
    const [device, extensions, access, fleet] = await Promise.allSettled([
      deps.device(fp),
      allPages((cursor) => deps.extensions({ fingerprint: fp, cursor })),
      deps.access(),
      deps.fleet(),
    ]);
    if (generation !== this.generation) return;
    this.canManage = access.status === 'fulfilled' && access.value.manage;
    this.fleetView = fleet.status === 'fulfilled' && fleet.value.view;
    if (device.status === 'rejected') {
      this.status =
        device.reason instanceof NotFoundError ? 'not_found' : 'error';
      return;
    }
    this.device = device.value;
    this.extensionsPartial =
      extensions.status === 'fulfilled' && !!extensions.value.next_cursor;
    this.extensions =
      extensions.status === 'fulfilled'
        ? sortDeviceExtensions(
            extensions.value.items.filter(
              (row): row is InstalledExtension => 'fingerprint' in row
            )
          )
        : null;
    this.status = 'ready';
  }

  private async saveLabel(label: string | null): Promise<void> {
    if (!this.canManage || this.saving) return;
    this.saving = true;
    try {
      this.device = await this.deps.setLabel(this.fingerprint, label);
      this.editingLabel = false;
      showToast(label ? 'Label saved.' : 'Label cleared.', 'success');
    } catch {
      showToast('The label could not be saved.', 'danger');
    } finally {
      this.saving = false;
    }
  }

  private async deleteDevice(device: DiscoveryDevice): Promise<void> {
    if (!this.canManage || this.saving) return;
    const confirmed = await confirmDialog({
      title: 'Delete device',
      message: `Delete ${deviceName(device)} from discovery?`,
      detail:
        'This permanently deletes its discovery reports, findings and inventory. If the device reports again, it will reappear.',
      confirmLabel: 'Delete device',
      variant: 'danger',
    });
    if (!confirmed || device !== this.device || !this.isConnected) return;
    this.saving = true;
    try {
      await this.deps.deleteDevice(device.fingerprint);
      if (device.fingerprint === this.fingerprint) this.status = 'not_found';
      showToast('Device deleted.', 'success');
    } catch (error) {
      if (
        error instanceof NotFoundError &&
        device.fingerprint === this.fingerprint
      ) {
        this.status = 'not_found';
      } else {
        showToast('The device could not be deleted.', 'danger');
      }
    } finally {
      this.saving = false;
    }
  }

  private renderHeader(device: DiscoveryDevice | null): TemplateResult {
    const name = device ? deviceName(device) : 'Device';
    return html`<view-header
      headerText=${name}
      width="wide"
      .crumbs=${[{ label: 'Compliance', href: complianceHref() }]}
    >
      <a slot="top" class="back" href=${complianceHref()}>← Compliance</a>
      ${
        device
          ? html`<div slot="description" class="identity-line">
              ${deviceContext(device)}
              ${currentConsoleSession()?.enabled && isNewConsole() ? html`<a href=${'/console/devices/' + encodeURIComponent(device.fingerprint) + '?tab=evidence'}>Check evidence</a>` : nothing}
            </div>`
          : nothing
      }
    </view-header>`;
  }

  private renderFacts(device: DiscoveryDevice): TemplateResult {
    const os = device.os
      ? [osLabel(device.os), device.os_version].filter(Boolean).join(' ')
      : null;
    return html`<sl-card data-testid="device-facts">
      <div slot="header" class="card-title">Machine</div>
      ${factList([
        ['Hostname', device.hostname],
        ['OS user', device.os_user],
        ['Operating system', os],
        ['Hardware model', device.hardware_model],
        ['Serial number', device.serial_number],
        ['CLI version', device.cli_version],
        ['Last report', device.reported_at ? when(device.reported_at) : null],
      ])}
      ${factList(
        [
          [
            'First seen',
            device.first_seen_at ? when(device.first_seen_at) : null,
          ],
          ['Last seen', device.last_seen_at ? when(device.last_seen_at) : null],
        ],
        'Not recorded'
      )}
      <p class="fingerprint" data-testid="fingerprint">
        Fingerprint <code>${device.fingerprint}</code>
      </p>
      ${
        this.fleetView
          ? html`<p>
              <a
                data-testid="fleet-link"
                href=${fleetHref('fp:' + device.fingerprint)}
                >Open in Device fleet</a
              >
            </p>`
          : nothing
      }
    </sl-card>`;
  }

  private renderLabel(device: DiscoveryDevice): TemplateResult {
    if (!this.canManage)
      return device.label
        ? html`<p class="meta">Label set by an administrator.</p>`
        : html``;
    return html`<sl-card data-testid="device-label">
      <div slot="header" class="card-title">Label</div>
      <p class="meta">Overrides the hostname everywhere in the console.</p>
      ${
        this.editingLabel
          ? html`<form
              @submit=${(event: Event) => {
                event.preventDefault();
                void this.saveLabel(this.labelDraft.trim() || null);
              }}
            >
              <sl-input
                label="Device label"
                maxlength=${DEVICE_LABEL_MAX_LENGTH}
                .value=${this.labelDraft}
                @sl-input=${(event: Event) =>
                  (this.labelDraft = (event.target as HTMLInputElement).value)}
              ></sl-input>
              <div class="actions">
                <sl-button
                  type="submit"
                  variant="primary"
                  size="small"
                  class="save-label"
                  ?loading=${this.saving}
                  >Save</sl-button
                >
                <sl-button
                  size="small"
                  @click=${() => (this.editingLabel = false)}
                  >Cancel</sl-button
                >
              </div>
            </form>`
          : html`<div class="actions">
              <span
                >${device.label ?? html`<span class="meta">No label</span>`}</span
              >
              <sl-button
                size="small"
                class="edit-label"
                @click=${() => {
                  this.labelDraft = device.label ?? '';
                  this.editingLabel = true;
                }}
                >${device.label ? 'Change' : 'Set label'}</sl-button
              >
              ${
                device.label
                  ? html`<sl-button
                      size="small"
                      variant="text"
                      class="clear-label"
                      ?disabled=${this.saving}
                      @click=${() => void this.saveLabel(null)}
                      >Clear</sl-button
                    >`
                  : nothing
              }
            </div>`
      }
    </sl-card>`;
  }

  private renderPeople(device: DiscoveryDevice): TemplateResult {
    return html`<sl-card data-testid="device-people">
      <div slot="header" class="card-title">People</div>
      ${
        device.people.length
          ? html`<ul class="rows">
              ${device.people.map(
                (person) =>
                  html`<li>
                    <div class="row-main">
                      <a href=${personHref(person.id)}>${person.name}</a>
                      ${person.claimed ? claimedBadge() : nothing}
                      ${person.email ? html`<span class="meta">${person.email}</span>` : nothing}
                    </div>
                  </li>`
              )}
            </ul>`
          : html`<p class="card-empty">No person linked.</p>`
      }
      <p class="meta">
        <a href=${consoleHref('/console/runtime-sessions')}>Agent sessions</a>
      </p>
    </sl-card>`;
  }

  private renderAgents(device: DiscoveryDevice): TemplateResult {
    return html`<sl-card data-testid="device-agents">
      <div slot="header" class="card-title">Agents</div>
      ${
        device.agents.length
          ? html`<ul class="rows">
              ${device.agents.map(
                (agent) =>
                  html`<li>
                    <div class="row-main">
                      <span>${agentLabel(agent.agent_kind)}</span>
                      <span class="meta"
                        >${agent.version ?? 'Version not reported'}</span
                      >
                    </div>
                    <span class="meta"
                      >${agent.onboarded ? 'Onboarded' : 'Not onboarded'}</span
                    >
                    ${
                      agent.agent_kind === 'codex' ||
                      agent.agent_kind === 'codex_cli'
                        ? renderCodexPolicy(device.codex_managed_policies ?? [])
                        : nothing
                    }
                  </li>`
              )}
            </ul>`
          : html`<p class="card-empty">No agents reported.</p>`
      }
    </sl-card>`;
  }

  private renderExtensions(): TemplateResult {
    const rows = this.extensions;
    return html`<sl-card data-testid="device-extensions">
      <div slot="header" class="card-title">Extensions</div>
      ${
        rows === null
          ? html`<p class="card-empty" role="alert">
              Extensions could not be loaded.
            </p>`
          : rows.length
            ? html`<div class="table-scroll">
                <table class="styled-table">
                  <thead>
                    <tr>
                      <th>Extension</th>
                      <th>Type</th>
                      <th>Agent</th>
                      <th>Version</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${rows.map(
                      (row) =>
                        html`<tr>
                          <td>
                            <a href=${complianceHref(extensionHref(row))}
                              >${displayName(row)}</a
                            >
                            ${row.effective_state === 'content_changed' ? html`<div class="meta">Changed since approval${row.content_hash ? html` · Current <code title=${row.content_hash}>${shortHash(row.content_hash)}</code>` : nothing}</div>` : nothing}
                          </td>
                          <td>
                            ${extensionKindLabel(row.extension_kind)}
                            ${row.scope === 'managed' ? html`<div class="meta">${extensionScopeLabel(row.scope)}</div>` : nothing}
                          </td>
                          <td>${agentLabel(row.agent_kind)}</td>
                          <td>${row.version ?? '—'}</td>
                          <td>
                            ${stateChip(row.effective_state ?? row.approval_state)}
                            ${
                              row.load_state === 'installed_but_not_loaded'
                                ? html`<sl-badge variant="neutral" pill
                                    >Installed, not loaded</sl-badge
                                  >`
                                : nothing
                            }
                          </td>
                        </tr>`
                    )}
                  </tbody>
                </table>
              </div>`
            : html`<p class="card-empty">No extensions reported.</p>`
      }
      ${
        this.extensionsPartial && rows
          ? html`<p class="meta" data-testid="rows-partial">
              Showing the first ${rows.length} extensions; more exist.
            </p>`
          : nothing
      }
    </sl-card>`;
  }

  render() {
    if (this.redesigned) {
      const session = currentConsoleSession();
      if (!session?.enabled) return nothing;
      return keyed(
        this.fingerprint,
        html`<device-page
          .session=${session}
          .fingerprint=${this.fingerprint}
          .tab=${this.tab}
          .finding=${this.finding}
          .deps=${this.deps}
          @device-tab=${(e: CustomEvent<DeviceTab>) => {
            const root =
              '/console/devices/' + encodeURIComponent(this.fingerprint);
            Router.go(e.detail === 'agents' ? root : root + '?tab=' + e.detail);
          }}
        ></device-page>`
      );
    }
    if (this.status === 'loading')
      return html`${this.renderHeader(null)}
        <div class="content"><sl-skeleton effect="none"></sl-skeleton></div>`;
    if (this.status === 'not_found')
      return html`${this.renderHeader(null)}
        <div class="content">
          <p class="page-message" data-testid="not-found">
            No device with this identifier reports to this account.
            <a href=${complianceHref()}>Back to Compliance</a>
          </p>
        </div>`;
    if (this.status === 'error' || !this.device)
      return html`${this.renderHeader(null)}
        <div class="content">
          <p class="page-message" role="alert">
            This device could not be loaded.
            <sl-button size="small" @click=${() => void this.load()}
              >Retry</sl-button
            >
          </p>
        </div>`;
    const device = this.device;
    return html`${this.renderHeader(device)}
      <div class="content">
        <div class="detail-grid">
          ${this.renderFacts(device)} ${this.renderLabel(device)}
          ${this.renderPeople(device)} ${this.renderAgents(device)}
        </div>
        ${this.renderExtensions()}
        ${
          this.canManage
            ? html`<sl-button
                class="delete-device"
                variant="danger"
                outline
                ?disabled=${this.saving}
                @click=${() => void this.deleteDevice(device)}
                >Delete device</sl-button
              >`
            : nothing
        }
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'compliance-device-view': ComplianceDeviceView;
  }
}
