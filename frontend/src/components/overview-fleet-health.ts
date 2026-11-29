/**
 * Fleet health: the Compliance page's counts in one strip, plus what is
 * waiting on a person.
 *
 * The numbers come from the same reads and the same `buildRegister` as
 * Settings > Compliance, so there is one source of truth. The device fleet
 * reads run only where the fleet capability is reported (`fleetAccess`);
 * elsewhere the strip shows the extension counts, as the Compliance page
 * does, and says where team compliance lives.
 */
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';

import consoleStyles from '../styles/console-styles.css?inline';
import {
  buildRegister,
  getExtensionStateCounts,
  type ComplianceSummary,
  type ExtensionStateCounts,
} from '../compliance-api';
import {
  fleetAccess,
  getDeviceFleet,
  getFleetFindings,
  type DeviceFleetPage,
} from '../device-fleet-api';
import { formatRelativeTime } from './relative-time-label';

export const COMPLIANCE_HREF = '/console/settings/compliance';

/** Waiting-on-a-person inputs the page already holds. */
export interface WaitingInputs {
  /** Pending, unexpired approvals; null while unknown. */
  approvals: { count: number; oldestAt: string | null } | null;
  /** Sessions waiting for approval or for the person's turn. */
  sessionsWaiting: number | null;
  /** Spend against the tightest budget, when a budget exists. */
  budget: { spentUsd: number; limitUsd: number; label: string } | null;
}

export interface HealthTile {
  key: string;
  label: string;
  value: number;
  href: string;
  /** True when a non-zero value needs action. */
  alert: boolean;
  detail?: string;
}

/** The Compliance tiles, as counts that link to the page. */
export function healthTiles(
  counts: ExtensionStateCounts | null,
  summary: ComplianceSummary | null
): HealthTile[] {
  const tiles: HealthTile[] = [];
  if (summary) {
    tiles.push({
      key: 'not-onboarded',
      label: 'Agents discovered, not onboarded',
      value: summary.agentsNotOnboarded,
      href: COMPLIANCE_HREF,
      alert: summary.agentsNotOnboarded > 0,
    });
    const traffic = summary.findingsByReason['traffic_without_runner'] ?? 0;
    tiles.push({
      key: 'unapproved-agents',
      label: 'Agents without an approved runner',
      value: traffic,
      href: COMPLIANCE_HREF,
      alert: traffic > 0,
    });
  }
  if (counts)
    tiles.push({
      key: 'unapproved-extensions',
      label: 'Extensions loaded, not approved',
      value: counts.unapproved + counts.unknown,
      href: COMPLIANCE_HREF,
      alert: counts.unapproved > 0,
      detail: `${counts.unapproved} unapproved · ${counts.unknown} not decided`,
    });
  if (summary) {
    const silent = summary.devicesStale + summary.devicesNeverReported;
    tiles.push({
      key: 'devices-silent',
      label: 'Devices not reporting',
      value: silent,
      href: COMPLIANCE_HREF,
      alert: silent > 0,
      detail: `${summary.devicesStale} stale · ${summary.devicesNeverReported} never reported`,
    });
    tiles.push({
      key: 'open-findings',
      label: 'Open findings',
      value: summary.openFindings,
      href: COMPLIANCE_HREF,
      alert: summary.openFindings > 0,
    });
  }
  return tiles;
}

@customElement('overview-fleet-health')
export class OverviewFleetHealth extends LitElement {
  @property({ attribute: false }) waiting: WaitingInputs = {
    approvals: null,
    sessionsWaiting: null,
    budget: null,
  };
  /** Test seam: skip the reads. */
  @property({ attribute: false }) preset: {
    counts: ExtensionStateCounts | null;
    summary: ComplianceSummary | null;
    team: boolean;
  } | null = null;

  /**
   * The host already reads the device fleet (the Overview's Inventory);
   * wait for its page instead of reading it again.
   */
  @property({ type: Boolean, attribute: 'fleet-from-host' })
  fleetFromHost = false;
  /** The host's fleet access and page; undefined while it loads. */
  @property({ attribute: false }) hostFleet:
    { view: boolean; page: DeviceFleetPage | null } | undefined = undefined;

  @state() private counts: ExtensionStateCounts | null = null;
  @state() private summary: ComplianceSummary | null = null;
  @state() private team = false;
  @state() private loaded = false;
  @state() private failed = false;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .strip {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-x-small);
      }
      .strip > a.tile {
        flex: 1 1 150px;
        max-width: 240px;
      }
      .group-title {
        font-size: var(--console-text-eyebrow);
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--console-meta-color);
        margin: 0 0 var(--sl-spacing-2x-small);
      }
      .groups {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium) var(--sl-spacing-large);
      }
      .groups > div {
        flex: 1 1 320px;
        min-width: 0;
      }
      a.tile {
        display: flex;
        flex-direction: column;
        gap: 2px;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border: 1px solid var(--sl-color-neutral-200);
        border-radius: var(--sl-border-radius-medium);
        background: var(--sl-color-neutral-0);
        color: inherit;
        text-decoration: none;
        min-width: 0;
      }
      a.tile:hover,
      a.tile:focus-visible {
        border-color: var(--sl-color-primary-400);
      }
      a.tile.alert {
        border-left: 3px solid var(--sl-color-warning-500);
      }
      .value {
        font-size: var(--console-stat-value);
        font-weight: 600;
        line-height: 1.1;
        font-variant-numeric: tabular-nums;
        color: var(--sl-color-neutral-900);
      }
      .label {
        font-size: var(--console-text-meta);
        color: var(--sl-color-neutral-700);
      }
      .detail {
        font-size: var(--console-text-eyebrow);
        color: var(--console-meta-color);
      }
      .note {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
        margin: var(--sl-spacing-2x-small) 0 0;
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (this.preset) {
      this.counts = this.preset.counts;
      this.summary = this.preset.summary;
      this.team = this.preset.team;
      this.loaded = true;
      return;
    }
    if (!this.fleetFromHost) void this.load();
  }

  protected updated(changed: Map<string, unknown>): void {
    if (
      this.fleetFromHost &&
      !this.preset &&
      changed.has('hostFleet') &&
      this.hostFleet
    )
      void this.load(this.hostFleet);
  }

  /**
   * Re-read every count. The host's fleet page is a page-load snapshot, so a
   * refresh reads the device fleet again under the host's access decision.
   */
  refresh(): Promise<void> {
    if (this.preset) return Promise.resolve();
    if (this.fleetFromHost)
      return this.hostFleet
        ? this.load({ view: this.hostFleet.view, page: null })
        : Promise.resolve();
    return this.load();
  }

  /** Same reads as Settings > Compliance, gated the same way. */
  async load(host?: {
    view: boolean;
    page: DeviceFleetPage | null;
  }): Promise<void> {
    try {
      this.team = host
        ? host.view
        : (await fleetAccess().catch(() => ({ view: false }))).view;
      const [counts, fleet, findings] = await Promise.all([
        getExtensionStateCounts().catch(() => null),
        host?.page
          ? Promise.resolve(host.page)
          : this.team
            ? getDeviceFleet()
            : Promise.resolve(null),
        this.team ? getFleetFindings() : Promise.resolve(null),
      ]);
      this.counts = counts;
      this.summary =
        fleet && findings ? buildRegister(fleet, findings.items).summary : null;
      this.failed = false;
    } catch {
      this.failed = true;
    } finally {
      this.loaded = true;
    }
  }

  private renderTile(tile: HealthTile) {
    return html`<a
      class="tile ${tile.alert ? 'alert' : ''}"
      href=${tile.href}
      data-testid="health-${tile.key}"
    >
      <span class="value">${tile.value.toLocaleString()}</span>
      <span class="label">${tile.label}</span>
      ${tile.detail ? html`<span class="detail">${tile.detail}</span>` : nothing}
    </a>`;
  }

  private waitingTiles(): HealthTile[] {
    const { approvals, sessionsWaiting, budget } = this.waiting;
    const tiles: HealthTile[] = [];
    if (approvals)
      tiles.push({
        key: 'approvals',
        label: 'Open approvals',
        value: approvals.count,
        href: '/console/approvals',
        alert: approvals.count > 0,
        detail: approvals.oldestAt
          ? `Oldest asked ${formatRelativeTime(approvals.oldestAt)}`
          : undefined,
      });
    if (sessionsWaiting !== null)
      tiles.push({
        key: 'sessions-waiting',
        label: 'Sessions waiting on a person',
        value: sessionsWaiting,
        href: '/console/runtime-sessions',
        alert: sessionsWaiting > 0,
      });
    if (budget) {
      const pct = budget.limitUsd > 0 ? budget.spentUsd / budget.limitUsd : 0;
      tiles.push({
        key: 'budget',
        label: `Spend vs ${budget.label}`,
        value: Math.round(pct * 100),
        href: '/console/cost',
        alert: pct >= 0.8,
        detail: `$${budget.spentUsd.toFixed(2)} of $${budget.limitUsd.toFixed(2)}`,
      });
    }
    return tiles;
  }

  render() {
    if (!this.loaded) return nothing;
    const tiles = healthTiles(this.counts, this.summary);
    const waiting = this.waitingTiles();
    if (tiles.length === 0 && waiting.length === 0) return nothing;
    return html`<section
      class="content-card"
      aria-label="Fleet health"
      data-testid="overview-fleet-health"
      style="padding: var(--sl-spacing-small) var(--sl-spacing-medium)"
    >
      <div class="groups">
        ${
          tiles.length
            ? html`<div>
                <p class="group-title">
                  <a href=${COMPLIANCE_HREF}>Fleet health</a>
                </p>
                <div class="strip">${tiles.map((t) => this.renderTile(t))}</div>
                ${
                  this.team
                    ? nothing
                    : html`<p class="note" data-testid="health-edition-note">
                        Agents, devices and findings across the team are part of
                        Preloop Cloud Team and Preloop Enterprise.
                      </p>`
                }
              </div>`
            : nothing
        }
        ${
          waiting.length
            ? html`<div>
                <p class="group-title">Waiting and spend</p>
                <div class="strip">
                  ${waiting.map((t) =>
                    t.key === 'budget'
                      ? html`<a
                          class="tile ${t.alert ? 'alert' : ''}"
                          href=${t.href}
                          data-testid="health-budget"
                          ><span class="value">${t.value}%</span
                          ><span class="label">${t.label}</span
                          ><span class="detail">${t.detail}</span></a
                        >`
                      : this.renderTile(t)
                  )}
                </div>
              </div>`
            : nothing
        }
      </div>
      ${
        this.failed
          ? html`<p class="note">
              Fleet counts could not be loaded.
              <a href=${COMPLIANCE_HREF}>Open Compliance</a>
            </p>`
          : nothing
      }
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'overview-fleet-health': OverviewFleetHealth;
  }
}
