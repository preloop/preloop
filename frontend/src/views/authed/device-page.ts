import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import '../../components/device-evidence';
import type { DeviceEvidence } from '../../components/device-evidence';
import { confirmDialog, showToast } from '../../components/confirm-dialog';
import { request, DirectoryError } from '../../components/tool-directory';
import type { ConsoleSession } from '../../console-session';
import {
  focusConsoleHeading,
  pressConsoleLink,
} from '../../console-transition';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import consoleStyles from '../../styles/console-styles.css?inline';
import { agentLabel, extensionKindLabel } from '../../compliance-api';
import { displayName } from '../../components/extension-decision';
import { stateChip } from '../../components/compliance-detail-parts';
import {
  CHANNEL_LABEL,
  COVERAGE_LABEL,
  SETTINGS_LABEL,
  deviceSummaryPath,
  deviceTitle,
  maskFingerprint,
  nextAction,
  type DeviceSummary,
} from '../../discovery-progress-api';
import {
  DEVICE_LABEL_MAX_LENGTH,
  NotFoundError,
  deviceName,
  extensionHref,
  personHref,
  type DiscoveryDevice,
} from '../../discovery-devices-api';
import type {
  ExtensionKey,
  InstalledExtension,
} from '../../extension-inventory-api';
import {
  fleetFindingTitle,
  osLabel,
  type FleetFinding,
} from '../../device-fleet-api';
import { findingAgeText } from '../../utils/discovery-freshness';
import { SectionRefused } from '../../console-read-cache';
import type { DeviceDetailDeps } from './settings/compliance-device-view';
import { DEVICE_TABS, type DeviceTab } from './device-routes';
import { ruleSettingsHref } from './device-routes';
import { optionalSection, when } from './agent-collection';

const TAB_LABEL: Record<DeviceTab, string> = {
  agents: 'Agents',
  extensions: 'Extensions',
  evidence: 'Evidence',
  findings: 'Findings',
};

/** Open first, then the most recently opened. */
const FINDING_ORDER: Record<string, number> = {
  open: 0,
  unknown: 1,
  suppressed: 2,
  resolved: 3,
};
const FINDING_STATE: Record<string, [string, 'warning' | 'neutral']> = {
  open: ['Open', 'warning'],
  unknown: ['Cannot tell yet', 'neutral'],
  suppressed: ['Suppressed', 'neutral'],
  resolved: ['Resolved', 'neutral'],
};

const platformLabel = (p?: string | null): string | null =>
  !p ? null : p === 'darwin' ? 'macOS' : osLabel(p) || p;

/**
 * One device in the new console: who enrolled it, how and when, what it
 * runs, and the evidence for the current decision. Settings receipts,
 * inventory and runtime results stay separate facts; nothing here turns a
 * delivery or a seat report into proof of use.
 */
@customElement('device-page')
export class DevicePage extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  @property() fingerprint = '';
  @property() tab: DeviceTab = 'agents';
  /** A finding a classic fleet link named: selected and focused once. */
  @property() finding = '';
  @property({ attribute: false }) deps!: DeviceDetailDeps;
  @state() private summary?: DeviceSummary;
  @state() private summaryState:
    'loading' | 'ready' | 'missing' | 'failed' | 'denied' = 'loading';
  @state() private savedAt?: number;
  @state() private device?: DiscoveryDevice | null;
  @state() private deviceFailed = false;
  @state() private extensions: InstalledExtension[] | null = null;
  @state() private extensionsPartial = false;
  @state() private canManage = false;
  @state() private fleetView = false;
  /** Fleet management: rule thresholds and alert channels. */
  @state() private fleetManage = false;
  /** The finding already brought into focus for this visit. */
  private findingFocused = '';
  @state() private renaming = false;
  @state() private labelDraft = '';
  @state() private labelError = '';
  @state() private pendingLabel?: string | null;
  @state() private busy = false;
  @state() private findings?: FleetFinding[];
  @state() private findingsState:
    'idle' | 'loading' | 'ready' | 'failed' | 'denied' | 'unavailable' = 'idle';
  @state() private findingsSaved?: number;
  private generation = 0;
  private findingsGeneration = 0;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        max-width: 90rem;
        margin: 0 auto;
        padding: var(--sl-spacing-large);
        overflow-wrap: anywhere;
      }
      .crumbs {
        display: flex;
        gap: var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      a {
        color: var(--console-link-color);
      }
      header {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: flex-start;
        justify-content: space-between;
        flex-wrap: wrap;
        margin: var(--sl-spacing-x-small) 0 var(--sl-spacing-medium);
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1, 1.75rem);
      }
      .facts {
        display: flex;
        flex-wrap: wrap;
        gap: 0 var(--sl-spacing-x-small);
        color: var(--console-meta-color);
        margin-top: var(--sl-spacing-2x-small);
      }
      .facts > *:not(:last-child)::after {
        content: ' ·';
        color: var(--console-meta-color);
      }
      .head-actions {
        display: flex;
        gap: var(--sl-spacing-small);
        align-items: center;
      }
      details.more {
        position: relative;
      }
      details.more summary {
        list-style: none;
        cursor: pointer;
        border: 1px solid var(--console-button-border, var(--console-hairline));
        border-radius: var(--sl-border-radius-medium);
        padding: 0 var(--sl-spacing-medium);
        min-height: var(--target, 2.25rem);
        display: inline-flex;
        align-items: center;
      }
      details.more .menu {
        position: absolute;
        right: 0;
        z-index: 2;
        display: grid;
        min-width: 14rem;
        background: var(--console-surface, var(--console-page));
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: var(--sl-spacing-x-small) 0;
      }
      details.more .menu > * {
        text-align: left;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        background: none;
        border: 0;
        font: inherit;
        color: inherit;
        cursor: pointer;
        text-decoration: none;
      }
      details.more .menu .destructive {
        margin-top: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
        color: var(--sl-color-danger-600);
      }
      nav.tabs {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
        margin-bottom: var(--sl-spacing-large);
      }
      nav.tabs a {
        color: var(--console-meta-color);
        text-decoration: none;
        padding: var(--sl-spacing-x-small) 0;
        min-height: var(--target, 2.25rem);
        display: inline-flex;
        align-items: center;
      }
      nav.tabs a[aria-current='page'] {
        color: inherit;
        box-shadow: inset 0 -2px 0 var(--console-action);
      }
      section.panel {
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface, transparent);
        margin-bottom: var(--sl-spacing-medium);
      }
      section.panel h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
      }
      .line {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: center;
        justify-content: space-between;
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
      }
      .line:last-child {
        border-bottom: 0;
      }
      .line.selected {
        background: var(--console-selected-tint);
      }
      .finding-evidence pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        font-family: var(--console-font-mono);
        font-size: var(--console-text-meta);
      }
      .finding-links {
        margin-top: var(--sl-spacing-2x-small);
      }
      small {
        display: block;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .warning {
        padding: var(--sl-spacing-small) var(--sl-spacing-medium);
        border: 1px solid var(--sl-color-warning-600);
        border-radius: var(--sl-border-radius-medium);
        margin-bottom: var(--sl-spacing-medium);
      }
      [role='alert'] {
        color: var(--sl-color-warning-800);
      }
      form {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-small);
        align-items: flex-end;
        padding: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      form label {
        display: grid;
        gap: var(--sl-spacing-2x-small);
      }
      form input {
        font: inherit;
        color: inherit;
        background: var(--console-page);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        min-height: var(--target, 2.25rem);
        padding-inline: var(--sl-spacing-small);
        min-width: 16rem;
      }
      .skeleton sl-skeleton {
        display: block;
        height: 1.25rem;
        margin: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      @media (max-width: 767px) {
        :host {
          padding: var(--sl-spacing-medium);
        }
        header {
          flex-direction: column;
        }
        .line {
          flex-wrap: wrap;
          padding-inline: var(--sl-spacing-medium);
        }
        nav.tabs a,
        .facts a,
        details.more summary,
        details.more .menu > * {
          min-height: 44px;
        }
        form input {
          min-width: 0;
          width: 100%;
        }
      }
      @media (prefers-reduced-motion: reduce) {
        * {
          transition: none !important;
          animation: none !important;
        }
      }
    `,
  ];

  private get live(): boolean {
    return Boolean(
      this.isConnected && this.session?.enabled && !this.session.cache.disposed
    );
  }

  private can(permission: string): boolean {
    return this.live && hasPermission(this.session.permissions, permission);
  }

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    this.generation++;
    this.findingsGeneration++;
    super.disconnectedCallback();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (
      changed.has('fingerprint') &&
      changed.get('fingerprint') !== undefined
    ) {
      this.findings = undefined;
      this.findingsState = 'idle';
      void this.load();
    }
    if (
      (changed.has('tab') || changed.has('fingerprint')) &&
      this.tab === 'findings' &&
      this.findingsState === 'idle'
    )
      void this.loadFindings();
    if (changed.has('tab') && changed.get('tab') !== undefined) this.focusTab();
    if (changed.has('finding')) this.findingFocused = '';
    this.focusFinding();
    // Tell the frame the title exists so a cold load or Enter on a Devices
    // row can land on it. The frame keeps a control already focused here.
    const heading = this.renderRoot.querySelector('h1[data-device-heading]');
    if (heading && heading !== this.announcedHeading) {
      this.announcedHeading = heading;
      this.dispatchEvent(
        new CustomEvent('console-view-heading-ready', {
          bubbles: true,
          composed: true,
        })
      );
    }
  }

  /** The title last announced to the frame. */
  private announcedHeading: Element | null = null;

  /** The control that left each tab, so Back can return focus to it. */
  private returnFocus = new Map<DeviceTab, HTMLElement>();

  /** The focused element inside this page, or null when focus is elsewhere. */
  private focusedInside(): HTMLElement | null {
    let active = document.activeElement;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    let node: Node | null = active;
    while (node && node !== this)
      node = node.parentNode ?? (node as ShadowRoot).host ?? null;
    return node ? (active as HTMLElement) : null;
  }

  /**
   * A tab change keeps the path, so the frame does not hand focus over.
   * Entering a tab focuses the page heading; returning to one through history
   * focuses the control that left it. Focus moved outside the page is kept.
   */
  private focusTab(): void {
    const active = document.activeElement;
    if (active && active !== document.body && !this.focusedInside()) return;
    const back = this.returnFocus.get(this.tab);
    this.returnFocus.delete(this.tab);
    if (back?.isConnected) back.focus({ preventScroll: true });
    else {
      const heading = this.renderRoot.querySelector<HTMLElement>('h1');
      if (heading) focusConsoleHeading(heading);
    }
  }

  private get root(): string {
    return '/console/devices/' + encodeURIComponent(this.fingerprint);
  }

  /** Summary first from cache, then refreshed; the detail and inventory follow. */
  async load(): Promise<void> {
    if (!this.live) return;
    const generation = ++this.generation;
    const fp = this.fingerprint;
    if (!this.can('view_agents')) {
      this.summaryState = 'denied';
      return;
    }
    const read = this.session.cache.read(
      { resource: 'device.summary', filters: { fp } },
      (signal) => request<DeviceSummary>(deviceSummaryPath(fp), { signal })
    );
    if (read.hit) {
      this.summary = read.hit.value;
      this.savedAt = read.hit.savedAt;
      this.summaryState = 'ready';
    } else if (!this.summary) this.summaryState = 'loading';
    const detail = Promise.allSettled([
      this.deps.device(fp),
      this.deps.extensions({ fingerprint: fp }),
      this.deps.access(),
      this.deps.fleet(),
    ]);
    try {
      const summary = await read.refresh;
      if (generation !== this.generation || !this.live) return;
      this.summary = summary;
      this.savedAt = Date.now();
      this.summaryState = 'ready';
      document.title = pageTitle(deviceTitle(summary));
    } catch (error) {
      if (generation !== this.generation || !this.isConnected) return;
      // A refused read also retires the cache scope; say so before leaving.
      if (
        error instanceof DirectoryError &&
        [401, 403].includes(error.status)
      ) {
        this.summary = undefined;
        this.device = undefined;
        this.summaryState = 'denied';
        return;
      }
      if (!this.live) return;
      if (error instanceof DirectoryError && error.status === 404)
        this.summaryState = 'missing';
      else if (!this.summary) this.summaryState = 'failed';
      else this.summaryState = 'ready';
      if (error instanceof DirectoryError && error.status !== 404)
        this.deviceFailed = true;
    }
    const [device, extensions, access, fleet] = await detail;
    if (generation !== this.generation || !this.live) return;
    this.canManage = access.status === 'fulfilled' && access.value.manage;
    this.fleetView = fleet.status === 'fulfilled' && fleet.value.view;
    this.fleetManage =
      fleet.status === 'fulfilled' && fleet.value.manage === true;
    this.device =
      device.status === 'fulfilled'
        ? device.value
        : device.reason instanceof NotFoundError
          ? null
          : this.device;
    this.deviceFailed =
      device.status === 'rejected' && !(device.reason instanceof NotFoundError);
    if (extensions.status === 'fulfilled') {
      this.extensions = extensions.value.items.filter(
        (row): row is InstalledExtension => 'fingerprint' in row
      );
      this.extensionsPartial = !!extensions.value.next_cursor;
    } else this.extensions = null;
    if (this.summaryState === 'missing' && this.device)
      this.summaryState = 'ready';
  }

  /** May this person see fleet findings? Unknown until the reads return. */
  private get findingsVisible(): boolean {
    return (
      this.fleetView ||
      (this.summary?.open_findings ?? null) !== null ||
      this.tab === 'findings'
    );
  }

  /**
   * Fleet findings for this machine only, cached then refreshed. A refusal
   * stays inside this tab instead of ending the page's read scope, and a
   * reply for an earlier machine or visit is dropped.
   */
  async loadFindings(): Promise<void> {
    const load = this.deps.findings;
    if (!this.live) return;
    const generation = ++this.findingsGeneration;
    const fp = this.fingerprint;
    if (!load || !this.can('view_device_fleet')) {
      this.findingsState = load ? 'denied' : 'unavailable';
      return;
    }
    const read = this.session.cache.read(
      { resource: 'device.findings', filters: { fp } },
      optionalSection((signal) => load(fp, signal))
    );
    if (read.hit) {
      this.findings = read.hit.value;
      this.findingsSaved = read.hit.savedAt;
      this.findingsState = 'ready';
    } else this.findingsState = 'loading';
    try {
      const rows = await read.refresh;
      if (generation !== this.findingsGeneration || !this.live) return;
      this.findings = rows;
      this.findingsSaved = Date.now();
      this.findingsState = 'ready';
    } catch (error) {
      if (generation !== this.findingsGeneration || !this.isConnected) return;
      if (error instanceof SectionRefused) {
        this.findings = undefined;
        this.findingsState = 'denied';
      } else if (error instanceof DirectoryError && error.status === 404)
        this.findingsState = 'unavailable';
      // Keep the last dated answer beside the failure.
      else this.findingsState = 'failed';
    }
  }

  /** Bring a linked finding into view once its row exists. */
  private focusFinding(): void {
    if (
      this.tab !== 'findings' ||
      !this.finding ||
      this.findingFocused === this.finding
    )
      return;
    const row = [
      ...this.renderRoot.querySelectorAll<HTMLElement>('[data-finding]'),
    ].find((el) => el.dataset.finding === this.finding);
    if (!row) return;
    this.findingFocused = this.finding;
    row.scrollIntoView({ block: 'nearest' });
    row.focus({ preventScroll: true });
  }

  /** Where one finding leads: its extension, its rule and its alerts. */
  private findingLinks(row: FleetFinding): unknown {
    const evidence = row.evidence ?? {};
    const links: { label: string; href: string }[] = [];
    if (
      row.rule === 'unapproved_extension' &&
      typeof evidence.extension_id === 'string' &&
      typeof evidence.kind === 'string' &&
      typeof evidence.agent_kind === 'string' &&
      this.can('view_agents')
    )
      links.push({
        label: 'Review extension',
        href:
          extensionHref({
            agent_kind: evidence.agent_kind,
            extension_kind: evidence.kind as ExtensionKey['extension_kind'],
            extension_id: evidence.extension_id,
          }) +
          '?fingerprint=' +
          encodeURIComponent(this.fingerprint),
      });
    if (this.fleetManage) {
      links.push({ label: 'Rule settings', href: ruleSettingsHref(row.rule) });
      links.push({
        label: 'Alert channels',
        href: ruleSettingsHref(row.rule) + '-channels',
      });
    }
    return links.length
      ? html`<small class="finding-links"
          >${links.map(
            (link, index) =>
              html`${index ? ' · ' : ''}<a href=${link.href}>${link.label}</a>`
          )}</small
        >`
      : nothing;
  }

  private renderFindings(): unknown {
    const state = this.findingsState;
    const rows = [...(this.findings ?? [])].sort(
      (a, b) =>
        (FINDING_ORDER[a.state] ?? 9) - (FINDING_ORDER[b.state] ?? 9) ||
        Date.parse(b.opened_at) - Date.parse(a.opened_at)
    );
    const open = rows.filter((row) => row.state === 'open').length;
    if (state === 'denied')
      return html`<section class="panel" data-testid="device-findings">
        <p role="alert">
          You cannot see fleet findings here. An account admin can review your
          access.
        </p>
      </section>`;
    if (state === 'unavailable')
      return html`<section class="panel" data-testid="device-findings">
        <p role="note">
          Fleet findings are not available for this machine. They need the
          device fleet on this server and a fleet record for the machine.
        </p>
      </section>`;
    if ((state === 'loading' || state === 'idle') && !this.findings)
      return html`<section
        class="panel skeleton"
        aria-busy="true"
        data-testid="device-findings"
      >
        ${[1, 2, 3].map(() => html`<sl-skeleton effect="none"></sl-skeleton>`)}
      </section>`;
    return html`<section class="panel" data-testid="device-findings">
      <h2>Findings${this.findings ? ` · ${open} open` : ''}</h2>
      ${
        state === 'failed'
          ? html`<div class="line" role="alert">
              Could not load
              findings.${
                this.findingsSaved
                  ? ` Showing results saved ${new Date(this.findingsSaved).toLocaleString()}.`
                  : ''
              }
              <sl-button size="small" @click=${() => this.loadFindings()}
                >Retry</sl-button
              >
            </div>`
          : nothing
      }
      ${
        this.findings &&
        this.finding &&
        !rows.some((row) => row.id === this.finding)
          ? html`<div class="line" role="note" data-testid="finding-gone">
              The linked finding is no longer recorded for this machine. Its
              rule may have been turned off or the finding removed.
            </div>`
          : nothing
      }
      ${
        this.findings && !rows.length
          ? html`<div class="line">
              No findings for this machine. A fleet rule opens one when a report
              needs attention.
            </div>`
          : rows.map((row) => {
              const [label, variant] = FINDING_STATE[row.state] ?? [
                row.state,
                'neutral',
              ];
              const selected = row.id === this.finding;
              return html`<div
                class="line ${selected ? 'selected' : ''}"
                data-finding=${row.id}
                tabindex=${selected ? '-1' : nothing}
                aria-current=${selected ? 'true' : nothing}
              >
                <div>
                  ${fleetFindingTitle(row)}
                  <small
                    >${row.state === 'open' ? findingAgeText(row.opened_at) : html`Last checked ${when(row.last_evaluated_at)}`}${row.limitation ? html` · ${row.limitation}` : nothing}</small
                  >
                  ${this.findingLinks(row)}
                  ${
                    Object.keys(row.evidence ?? {}).length
                      ? html`<details class="finding-evidence">
                          <summary>Evidence</summary>
                          <pre>${JSON.stringify(row.evidence, null, 2)}</pre>
                        </details>`
                      : nothing
                  }
                </div>
                <span
                  >${
                    variant === 'warning'
                      ? html`<sl-badge class="chip" pill variant="warning"
                          >${label}</sl-badge
                        >`
                      : html`<sl-badge class="chip" pill variant="neutral"
                          >${label}</sl-badge
                        >`
                  }</span
                >
              </div>`;
            })
      }
    </section>`;
  }

  /** Check evidence: open Evidence and read the latest report again. */
  private async check(): Promise<void> {
    if (this.tab !== 'evidence') {
      this.go('evidence');
      return;
    }
    this.busy = true;
    this.session.cache.invalidate('device.summary', 'device.evidence');
    await Promise.all([
      this.load(),
      this.renderRoot.querySelector<DeviceEvidence>('device-evidence')?.check(),
    ]);
    this.busy = false;
  }

  private go(tab: DeviceTab): void {
    const from = this.focusedInside();
    if (from) this.returnFocus.set(this.tab, from);
    this.dispatchEvent(
      new CustomEvent('device-tab', {
        detail: tab,
        bubbles: true,
        composed: true,
      })
    );
  }

  private async rename(event: Event): Promise<void> {
    event.preventDefault();
    if (!this.canManage || this.pendingLabel !== undefined) return;
    const next = this.labelDraft.trim();
    if (next.length > DEVICE_LABEL_MAX_LENGTH) {
      this.labelError = `Use ${DEVICE_LABEL_MAX_LENGTH} characters or fewer.`;
      return;
    }
    if (/[@/\\]|[\u0000-\u001f]/.test(next)) {
      this.labelError = 'Use a name without slashes, @ or control characters.';
      return;
    }
    this.labelError = '';
    const previous = this.summary;
    this.pendingLabel = next || null;
    this.renaming = false;
    if (previous) this.summary = { ...previous, label: next || previous.label };
    try {
      const device = await this.deps.setLabel(this.fingerprint, next || null);
      if (!this.live) return;
      this.device = device;
      this.session.cache.invalidate(
        'device.summary',
        'devices.progress',
        'devices.progress.count'
      );
      showToast(
        next ? 'Device renamed.' : 'Label cleared. The reported name is used.',
        'success'
      );
      await this.load();
    } catch {
      if (!this.live) return;
      this.summary = previous;
      showToast(
        'The device could not be renamed. The previous name is kept.',
        'danger'
      );
    } finally {
      this.pendingLabel = undefined;
    }
  }

  private async deleteReports(): Promise<void> {
    if (!this.canManage || this.busy) return;
    const name = this.summary ? deviceTitle(this.summary) : 'this device';
    const ok = await confirmDialog({
      title: 'Delete reports',
      message: `Delete the reports from ${name}?`,
      detail:
        'This removes its discovery history, findings and inventory. Decisions stay in place. If the machine reports again, it reappears.',
      confirmLabel: 'Delete reports',
      variant: 'danger',
    });
    if (!ok || !this.live) return;
    this.busy = true;
    try {
      await this.deps.deleteDevice(this.fingerprint);
      this.session.cache.invalidate(
        'device.summary',
        'devices.progress',
        'devices.progress.count',
        'devices.account'
      );
      showToast('Reports deleted.', 'success');
      this.summaryState = 'missing';
      this.summary = undefined;
      this.device = null;
    } catch {
      showToast('The reports could not be deleted.', 'danger');
    } finally {
      this.busy = false;
    }
  }

  private renderFacts(s: DeviceSummary | undefined): unknown {
    const d = this.device;
    const people = d?.people ?? [];
    const agents = s ? s.governed + s.discovered : (d?.agents.length ?? 0);
    const extensions = s?.extensions.total ?? d?.extension_count ?? 0;
    const at = s?.observed_at ?? s?.received_at ?? d?.reported_at;
    const facts: unknown[] = [];
    if (s)
      facts.push(
        s.state === 'missing' && s.channel === 'unknown'
          ? 'Expected roster'
          : CHANNEL_LABEL[s.channel]
      );
    facts.push(at ? when(at) : 'No report yet');
    const platform = platformLabel(s?.platform ?? d?.os);
    if (platform) facts.push(platform);
    if (people.length && this.can('view_users'))
      facts.push(
        html`<a
            href=${personHref(people[0].id)}
            @pointerdown=${pressConsoleLink}
            >${people[0].name}</a
          >${people.length > 1 ? ` +${people.length - 1}` : ''}`
      );
    else if (s && !s.owners) facts.push('No owner linked');
    facts.push(
      html`<a
        href=${this.root}
        @click=${(e: Event) => this.tabClick(e, 'agents')}
        >${agents} agent${agents === 1 ? '' : 's'}</a
      >`
    );
    facts.push(
      html`<a
        href=${this.root + '?tab=extensions'}
        @click=${(e: Event) => this.tabClick(e, 'extensions')}
        >${extensions} extension${extensions === 1 ? '' : 's'}</a
      >`
    );
    if (this.can('manage_agents'))
      facts.push(
        html`<a
          href="/console/rules?discovery=1"
          @pointerdown=${pressConsoleLink}
          >Discovery rule</a
        >`
      );
    return html`<div class="facts" data-testid="device-facts">
      ${facts.map((f) => html`<span>${f}</span>`)}
    </div>`;
  }

  private tabClick(event: MouseEvent | Event, tab: DeviceTab): void {
    const e = event as MouseEvent;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button) return;
    event.preventDefault();
    this.go(tab);
  }

  private renderMore(): unknown {
    const items: unknown[] = [];
    if (this.canManage)
      items.push(
        html`<button
          type="button"
          @click=${(e: Event) => {
            (e.target as HTMLElement)
              .closest('details')
              ?.removeAttribute('open');
            this.labelDraft = this.summary?.label ?? this.device?.label ?? '';
            this.labelError = '';
            this.renaming = true;
            void this.updateComplete.then(() =>
              this.renderRoot
                .querySelector<HTMLInputElement>('form input')
                ?.focus()
            );
          }}
        >
          Rename device
        </button>`
      );
    if (this.summary?.channel === 'organization' && this.can('manage_account'))
      items.push(
        html`<a href="/console/settings/claude-organization"
          >Organization settings</a
        >`
      );
    if (this.fleetView)
      items.push(
        html`<a
          href=${'/console/devices?classic=1&device=' + encodeURIComponent('fp:' + this.fingerprint)}
          >Fleet detail</a
        >`
      );
    items.push(
      html`<a href=${this.root + '?classic=1'}>Classic device page</a>`
    );
    if (this.canManage)
      items.push(
        html`<button
          type="button"
          class="destructive"
          @click=${(e: Event) => {
            (e.target as HTMLElement)
              .closest('details')
              ?.removeAttribute('open');
            void this.deleteReports();
          }}
        >
          Delete reports
        </button>`
      );
    return html`<details class="more">
      <summary>More</summary>
      <div class="menu">${items}</div>
    </details>`;
  }

  private renderRename(): unknown {
    if (!this.renaming) return nothing;
    return html`<section class="panel">
      <form @submit=${this.rename}>
        <label
          >Device label
          <input
            maxlength=${DEVICE_LABEL_MAX_LENGTH + 1}
            .value=${this.labelDraft}
            aria-describedby="label-help"
            aria-invalid=${this.labelError ? 'true' : 'false'}
            @input=${(e: Event) => (this.labelDraft = (e.target as HTMLInputElement).value)}
          />
          <small id="label-help"
            >${this.labelError || 'Visible to the whole account. Clear it to use the reported name.'}</small
          >
        </label>
        <sl-button type="submit" variant="primary" size="small">Save</sl-button>
        <sl-button size="small" @click=${() => (this.renaming = false)}
          >Cancel</sl-button
        >
      </form>
    </section>`;
  }

  private renderAgents(s: DeviceSummary | undefined): unknown {
    const d = this.device;
    if (!d)
      return this.deviceFailed
        ? html`<p role="alert">
            Could not load the latest device report.
            <sl-button size="small" @click=${() => this.load()}
              >Retry</sl-button
            >
          </p>`
        : html`<section class="panel">
            <div class="line">
              <div>
                A new report will show which agents are on this machine.
                <small
                  >${s && nextAction(s) ? nextAction(s) : 'Check for a new report.'}</small
                >
              </div>
              ${this.can('manage_agents') ? html`<a href="/console/agents?dialog=onboard">Onboard agents</a>` : nothing}
            </div>
          </section>`;
    const governed = d.agents.filter((a) => a.onboarded);
    const discovered = d.agents.filter((a) => !a.onboarded);
    const line = (a: (typeof d.agents)[number]) =>
      html`<div class="line">
        <div>
          ${agentLabel(a.agent_kind)}
          <small
            >${a.version ?? 'Version not reported'}${a.enrolled?.length ? ` · ${a.enrolled.map((e) => e.name).join(', ')}` : ''}</small
          >
        </div>
        ${
          a.enrolled?.length === 1
            ? html`<a
                href=${'/console/agents/' + encodeURIComponent(a.enrolled[0].id)}
                @pointerdown=${pressConsoleLink}
                >Open agent</a
              >`
            : this.can('manage_agents')
              ? html`<a
                  href=${'/console/agents?reviewType=' + encodeURIComponent(a.agent_kind)}
                  >Review type</a
                >`
              : nothing
        }
      </div>`;
    return html` ${
        s && s.completeness && s.completeness !== 'complete'
          ? html`<p class="warning" role="status">
              The latest scan was partial, so it cannot prove removal. Last
              complete report ·
              ${s.complete_at ? when(s.complete_at) : 'none in this window'}.
            </p>`
          : nothing
      }
      <section class="panel" data-testid="governed-agents">
        <h2>Governed agents</h2>
        ${governed.length ? governed.map(line) : html`<div class="line"><small>No governed agent on this machine.</small></div>`}
        <div class="line">
          <div>
            Discovery
            <small
              >${s ? (COVERAGE_LABEL[s.state]?.[0] ?? s.state) : 'Inventory'} ·
              ${s?.extensions.total ?? d.extension_count}
              extensions${s?.runners ? ` · ${s.runners} runner${s.runners === 1 ? '' : 's'}` : ''}</small
            >
          </div>
          <sl-button size="small" @click=${() => this.go('extensions')}
            >Review</sl-button
          >
        </div>
      </section>
      ${
        discovered.length
          ? html`<section class="panel" data-testid="discovered-agents">
              <h2>Discovered agents</h2>
              ${discovered.map(line)}
            </section>`
          : nothing
      }
      <section class="panel" data-testid="device-people">
        <h2>People</h2>
        ${
          d.people.length
            ? d.people.map(
                (p) =>
                  html`<div class="line">
                    <div>
                      ${this.can('view_users') ? html`<a href=${personHref(p.id)}>${p.name}</a>` : p.name}
                      <small
                        >${p.claimed ? 'Claimed through a seat report, not verified on this machine' : 'Linked owner'}</small
                      >
                    </div>
                  </div>`
              )
            : html`<div class="line">
                <small
                  >No person linked. Seat reports alone do not identify a
                  machine.</small
                >
              </div>`
        }
      </section>
      <section class="panel" data-testid="device-machine">
        <h2>Machine</h2>
        <div class="line">
          <div>
            ${deviceName(d)}
            <small
              >${[platformLabel(d.os) && [platformLabel(d.os), d.os_version].filter(Boolean).join(' '), d.cli_version && 'CLI ' + d.cli_version, d.hardware_model].filter(Boolean).join(' · ') || 'No machine facts reported'}</small
            >
            <small
              >Fingerprint
              <code>${maskFingerprint(this.fingerprint)}</code></small
            >
            ${s?.first_report_at ? html`<small>First authenticated report ${when(s.first_report_at)}${s.first_reporter ? ` · ${s.first_reporter === 'organization' ? 'Claude organization plugin' : 'Preloop CLI'}` : ''}</small>` : nothing}
          </div>
        </div>
      </section>`;
  }

  private renderExtensions(): unknown {
    const rows = this.extensions;
    return html`<p class="warning" role="note">
        A decision applies to every machine in this account, not only this
        device.
        <a
          href=${'/console/agents/extensions?fingerprint=' + encodeURIComponent(this.fingerprint)}
          >Review in Extensions</a
        >
      </p>
      <section class="panel" data-testid="device-extensions">
        <h2>
          Extensions${rows ? ` · ${rows.length}${this.extensionsPartial ? '+' : ''}` : ''}
        </h2>
        ${
          rows === null
            ? html`<div class="line" role="alert">
                Could not load extensions.
                <sl-button size="small" @click=${() => this.load()}
                  >Retry</sl-button
                >
              </div>`
            : rows.length
              ? rows.map(
                  (row) =>
                    html`<div class="line">
                      <div>
                        ${displayName(row)}
                        <small
                          >${extensionKindLabel(row.extension_kind)} ·
                          ${agentLabel(row.agent_kind)} ·
                          ${row.version ?? 'Version not reported'}${row.load_state === 'installed_but_not_loaded' ? ' · Installed, not loaded' : ''}</small
                        >
                      </div>
                      <span
                        >${stateChip(row.effective_state ?? row.approval_state)}
                        <a href=${extensionHref(row)}>Review</a></span
                      >
                    </div>`
                )
              : html`<div class="line">
                  <small>No extensions reported.</small>
                </div>`
        }
        ${this.extensionsPartial ? html`<div class="line"><small>More extensions exist. Open Extensions to page through them.</small></div>` : nothing}
      </section>`;
  }

  private stateSentence(s: DeviceSummary | undefined): string {
    if (!s)
      return 'Check the latest report against the decision for this device.';
    const coverage = COVERAGE_LABEL[s.state]?.[0] ?? s.state;
    const settings =
      s.settings === 'current' && s.receipt_source === 'runner'
        ? 'Current settings reported by the device'
        : s.settings === 'manual'
          ? 'Settings reported manually, not device proof'
          : SETTINGS_LABEL[s.settings];
    return `${coverage}. ${settings}. Check the latest report against the decision for this device.`;
  }

  render() {
    if (!this.live && this.summaryState !== 'denied') return nothing;
    const s = this.summary;
    const title = this.pendingLabel
      ? this.pendingLabel
      : s
        ? deviceTitle(s)
        : this.device
          ? deviceName(this.device)
          : 'Device';
    const crumbs = html`<nav class="crumbs" aria-label="Breadcrumb">
      ${this.can('view_device_fleet') ? html`<a href="/console/devices" @pointerdown=${pressConsoleLink}>Devices</a>` : html`<a href="/console/agents" @pointerdown=${pressConsoleLink}>Agents</a>`}
      <span aria-hidden="true">›</span><span>${title}</span>
    </nav>`;
    if (this.summaryState === 'denied')
      return html`${crumbs}
        <header>
          <div><h1 tabindex="-1" data-device-heading>Device</h1></div>
        </header>
        <p role="alert">
          You cannot check evidence here. An account admin can review your
          access. <a href="/console">Home</a>
        </p>`;
    if (this.summaryState === 'missing' && !this.device)
      return html`${crumbs}
        <header>
          <div><h1 tabindex="-1" data-device-heading>Device</h1></div>
        </header>
        <p role="status" data-testid="not-found">
          No device with this identifier reports to this account.
          <a href="/console/devices">Devices</a>
        </p>`;
    const loading = this.summaryState === 'loading' && !s;
    return html`${crumbs}
      <header>
        <div>
          <h1 tabindex="-1" data-device-heading>
            ${title}${this.pendingLabel !== undefined ? html` <small>Saving…</small>` : nothing}
          </h1>
          ${loading ? html`<div class="skeleton" aria-busy="true"><sl-skeleton effect="none"></sl-skeleton></div>` : this.renderFacts(s)}
          <small
            >${this.stateSentence(s)}${s ? html` · <code>${maskFingerprint(this.fingerprint)}</code>` : nothing}</small
          >
        </div>
        <div class="head-actions">
          ${this.renderMore()}
          <sl-button
            variant="primary"
            ?loading=${this.busy}
            @click=${() => this.check()}
            >Check evidence</sl-button
          >
        </div>
      </header>
      ${
        this.summaryState === 'failed'
          ? html`<p role="alert">
              Could not load the latest device report.
              ${this.savedAt ? `Showing results saved ${new Date(this.savedAt).toLocaleString()}.` : ''}
              <sl-button size="small" @click=${() => this.load()}
                >Retry</sl-button
              >
            </p>`
          : nothing
      }
      <nav class="tabs" aria-label="Device">
        ${DEVICE_TABS.filter(
          (tab) => tab !== 'findings' || this.findingsVisible
        ).map(
          (tab) =>
            html`<a
              href=${tab === 'agents' ? this.root : this.root + '?tab=' + tab}
              aria-current=${this.tab === tab ? 'page' : 'false'}
              @click=${(e: MouseEvent) => this.tabClick(e, tab)}
              >${TAB_LABEL[tab]}${
                tab === 'findings' && this.summary?.open_findings
                  ? ` · ${this.summary.open_findings}`
                  : ''
              }</a
            >`
        )}
      </nav>
      ${this.renderRename()}
      ${
        loading
          ? html`<section class="panel skeleton" aria-busy="true">
              ${[1, 2, 3].map(() => html`<sl-skeleton effect="none"></sl-skeleton>`)}
            </section>`
          : this.tab === 'evidence'
            ? html`<device-evidence
                embedded
                .session=${this.session}
                .fingerprint=${this.fingerprint}
              ></device-evidence>`
            : this.tab === 'extensions'
              ? this.renderExtensions()
              : this.tab === 'findings'
                ? this.renderFindings()
                : this.renderAgents(s)
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'device-page': DevicePage;
  }
}
