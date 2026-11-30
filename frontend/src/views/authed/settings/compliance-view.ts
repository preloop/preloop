import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '../../../components/view-header.ts';
import '../../../components/compliance-policy-settings';
import type { CompliancePolicySettings } from '../../../components/compliance-policy-settings';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import { onboardCommandFor } from '../../../components/discovered-agents-panel';
import {
  getDiscoveryCandidates,
  updateDiscoveryCandidate,
  type DiscoveredAgentCandidate,
} from '../../../api';
import {
  extensionAccess,
  getExtensions,
  setExtensionApproval,
  type ExtensionKey,
} from '../../../extension-inventory-api';
import { SECTION_IDS } from '../../../compliance-settings';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { relativeTime } from '../../../utils/relative-time';
import { downloadBlob } from '../../../utils/records-format';
import {
  fleetAccess,
  fleetHref,
  getDeviceFleet,
  getFleetFindings,
} from '../../../device-fleet-api';
import {
  getDeliverySummary,
  type DeliverySummary,
} from '../../../extension-enforcement-api';
import {
  NO_DEVICE,
  UNASSIGNED,
  agentLabel,
  buildRegister,
  filterRows,
  getExtensionDecisions,
  getExtensionStateCounts,
  reasonLabel,
  registerCsv,
  type ComplianceFilters,
  type ComplianceRegister,
  type ExtensionDecisionEvent,
  type ExtensionFindingRef,
  type ExtensionStateCounts,
} from '../../../compliance-api';

/** Shown above the register; the rows are self-reported, never attested. */
export const REPORTED_NOT_ATTESTED =
  'Rows describe what software on each machine reported. They are not attested.';
export const EMPTY_REGISTER =
  'Nothing is out of policy on the devices that reported.';

/** An extension identity that can be decided on inline. */
export type InlineExtension = Pick<
  ExtensionKey,
  'agent_kind' | 'extension_kind' | 'extension_id'
> & {
  reason: string;
  approval_state: string;
  content_hash: string | null;
};

/** A capped list; `truncated` is true when the server holds more rows. */
export interface InlineList<T> {
  items: T[];
  truncated: boolean;
}

/** Overridable writes and reads for the inline decisions. */
export interface ComplianceActionDeps {
  access: () => Promise<{ view: boolean; manage: boolean }>;
  pendingExtensions: () => Promise<Partial<InlineList<InlineExtension>>>;
  candidates: () => Promise<Partial<InlineList<DiscoveredAgentCandidate>>>;
  setApproval: (
    extension: InlineExtension,
    state: 'approved' | 'unapproved',
    contentHash?: string
  ) => Promise<void>;
  ignoreCandidate: (id: string) => Promise<unknown>;
  confirm: (title: string, message: string, label: string) => Promise<boolean>;
}

export const defaultActionDeps: ComplianceActionDeps = {
  access: extensionAccess,
  pendingExtensions: async () => {
    const page = await getExtensions({ state: 'unapproved' });
    return {
      truncated: page.next_cursor !== null,
      items: page.items.map((row) => ({
        agent_kind: row.agent_kind,
        extension_kind: row.extension_kind,
        extension_id: row.extension_id,
        reason: 'unapproved',
        approval_state: row.approval_state,
        content_hash: null,
      })),
    };
  },
  candidates: async () => {
    const page = await getDiscoveryCandidates(['new']);
    return { items: page.items, truncated: page.truncated === true };
  },
  setApproval: (extension, state, contentHash) =>
    setExtensionApproval(
      { ...extension, approval_state: extension.approval_state as never },
      state,
      contentHash
    ),
  ignoreCandidate: (id) => updateDiscoveryCandidate(id, 'ignored'),
  confirm: (title, message, confirmLabel) =>
    confirmDialog({ title, message, confirmLabel }),
};

/**
 * The decisions a finding allows inline. A version outside its constraint
 * needs the constraint edited, which is the Extensions tab's job.
 */
export function inlineActions(
  ref: Pick<ExtensionFindingRef, 'reason' | 'approval_state' | 'content_hash'>
): Array<'approve' | 'unapprove' | 'pin'> {
  if (ref.reason === 'content_changed' || ref.reason === 'content_unverified')
    return ref.content_hash ? ['pin', 'unapprove'] : ['unapprove'];
  if (ref.approval_state === 'approved') return ['unapprove'];
  return ['approve'];
}

const ACTION_LABELS = {
  approve: 'Approve',
  unapprove: 'Mark unapproved',
  pin: 'Approve this content',
} as const;

function decisionText(event: ExtensionDecisionEvent): string {
  if (event.action === 'pin_added') return 'Pinned content';
  if (event.action === 'pin_removed') return 'Removed a content pin';
  const to = reasonLabel(event.new_state ?? 'unknown');
  return event.previous_state
    ? `${reasonLabel(event.previous_state)} → ${to}`
    : `Set to ${to}`;
}

@customElement('compliance-view')
export class ComplianceView extends LitElement {
  @state() private loading = true;
  @state() private team = false;
  @state() private error: string | null = null;
  @state() private counts: ExtensionStateCounts | null = null;
  @state() private decisions: ExtensionDecisionEvent[] = [];
  @state() private register: ComplianceRegister | null = null;
  @state() private enforcement: DeliverySummary | null = null;
  @state() private filters: ComplianceFilters = {};
  @state() private asOf: Date = new Date();
  @state() private canManage = false;
  @state() private pending: InlineExtension[] = [];
  @state() private candidates: DiscoveredAgentCandidate[] = [];
  @state() private truncatedLists: Array<'extensions' | 'agents'> = [];
  @state() private busy = '';
  @property({ attribute: false }) actions: ComplianceActionDeps =
    defaultActionDeps;
  private settingsReady = false;
  private dataReady = false;

  static styles = [
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      css`
        .section {
          margin-bottom: var(--sl-spacing-large);
        }
        .tiles {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr));
          gap: var(--sl-spacing-medium);
        }
        .tile h3 {
          margin: 0 0 var(--sl-spacing-x-small);
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
          font-weight: 500;
        }
        .tile .stat-value {
          font-size: var(--console-stat-value);
          font-weight: 600;
        }
        .tile .stat-subtext {
          display: block;
        }
        .bar {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: var(--sl-spacing-small);
          margin-bottom: var(--sl-spacing-medium);
        }
        .bar sl-select {
          min-width: 11rem;
        }
        .bar .count {
          margin-left: auto;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .honesty,
        .meta {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .chips {
          display: flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
        }
        .nowrap {
          white-space: nowrap;
        }
        td .sub {
          display: block;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .extension {
          display: block;
          padding: var(--sl-spacing-3x-small) 0;
        }
        .extension .sub {
          display: inline;
          margin-left: var(--sl-spacing-2x-small);
        }
        .inline-actions {
          display: inline-flex;
          flex-wrap: wrap;
          align-items: center;
          gap: var(--sl-spacing-2x-small);
          margin-left: var(--sl-spacing-x-small);
        }
        [id] {
          scroll-margin-top: var(--sl-spacing-large);
        }
        h2 {
          font-size: var(--console-text-card-title);
          margin: 0 0 var(--sl-spacing-small);
        }
      `,
    ],
  ];

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(): Promise<void> {
    this.loading = true;
    this.error = null;
    try {
      const [access, extensions] = await Promise.all([
        fleetAccess().catch(() => ({ view: false })),
        this.actions.access().catch(() => ({ view: false, manage: false })),
      ]);
      this.team = access.view;
      this.canManage = extensions.manage;
      const [pending, candidates] = await Promise.all([
        // The register carries extension findings on a fleet edition; the
        // single-account page lists unapproved extensions itself.
        !this.team && extensions.view
          ? this.actions
              .pendingExtensions()
              .catch((): Partial<InlineList<InlineExtension>> => ({}))
          : Promise.resolve<Partial<InlineList<InlineExtension>>>({}),
        extensions.view
          ? this.actions
              .candidates()
              .catch((): Partial<InlineList<DiscoveredAgentCandidate>> => ({}))
          : Promise.resolve<Partial<InlineList<DiscoveredAgentCandidate>>>({}),
      ]);
      this.pending = pending.items ?? [];
      this.candidates = candidates.items ?? [];
      this.truncatedLists = [
        ...(pending.truncated ? (['extensions'] as const) : []),
        ...(candidates.truncated ? (['agents'] as const) : []),
      ];
      const [counts, decisions, fleet, findings] = await Promise.all([
        getExtensionStateCounts(),
        getExtensionDecisions(20),
        this.team ? getDeviceFleet() : Promise.resolve(null),
        this.team ? getFleetFindings() : Promise.resolve(null),
      ]);
      this.counts = counts;
      this.decisions = decisions;
      // Enforcement is optional context: a viewer without access still sees
      // the rest of the page.
      this.enforcement = await getDeliverySummary().catch(() => null);
      this.register =
        fleet && findings ? buildRegister(fleet, findings.items) : null;
      this.asOf = new Date();
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Compliance data could not be loaded. Retry to refresh it.';
    } finally {
      this.loading = false;
    }
    this.dataReady = true;
    void this.revealHash();
  }

  /** Scroll to the section a link names, once both halves of the page exist. */
  private async revealHash(): Promise<void> {
    const id = window.location.hash.slice(1);
    if (!id || !this.settingsReady || !this.dataReady) return;
    await this.updateComplete;
    const settings = this.renderRoot.querySelector<CompliancePolicySettings>(
      'compliance-policy-settings'
    );
    if (settings?.reveal(id)) return;
    this.renderRoot
      .querySelector<HTMLElement>(`#${CSS.escape(id)}`)
      ?.scrollIntoView({ block: 'start' });
  }

  private onSettingsLoaded(): void {
    this.settingsReady = true;
    void this.revealHash();
  }

  private async decide(
    extension: InlineExtension,
    action: 'approve' | 'unapprove' | 'pin'
  ): Promise<void> {
    if (!this.canManage || this.busy) return;
    const name = `${extension.extension_id} (${extension.extension_kind})`;
    const message =
      action === 'pin'
        ? `Approves ${name} with the content this device reported. Other content stays out of policy.`
        : action === 'approve'
          ? `Approves ${name} for every device and person on this account.`
          : `Marks ${name} unapproved for every device and person on this account.`;
    if (
      !(await this.actions.confirm(
        `${ACTION_LABELS[action]}?`,
        message,
        ACTION_LABELS[action]
      ))
    )
      return;
    const key = `${extension.agent_kind}/${extension.extension_kind}/${extension.extension_id}`;
    this.busy = key;
    try {
      await this.actions.setApproval(
        extension,
        action === 'unapprove' ? 'unapproved' : 'approved',
        action === 'pin' ? (extension.content_hash ?? undefined) : undefined
      );
      showToast(
        `${ACTION_LABELS[action]}: ${extension.extension_id}.`,
        'success'
      );
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The decision was not saved.',
        'danger'
      );
    } finally {
      this.busy = '';
    }
  }

  private async ignore(candidate: DiscoveredAgentCandidate): Promise<void> {
    if (!this.canManage || this.busy) return;
    if (
      !(await this.actions.confirm(
        'Ignore this agent?',
        `${agentLabel(candidate.agent_kind)} on device ${candidate.workstation_fingerprint.slice(0, 8)} stops counting as out of policy. You can restore it from Agents.`,
        'Ignore'
      ))
    )
      return;
    this.busy = candidate.id;
    try {
      await this.actions.ignoreCandidate(candidate.id);
      showToast(`Ignored ${agentLabel(candidate.agent_kind)}.`, 'success');
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The agent was not updated.',
        'danger'
      );
    } finally {
      this.busy = '';
    }
  }

  private renderActions(extension: InlineExtension) {
    if (!this.canManage) return nothing;
    const key = `${extension.agent_kind}/${extension.extension_kind}/${extension.extension_id}`;
    return html`<span class="inline-actions">
      ${inlineActions(extension).map(
        (action) =>
          html`<sl-button
            size="small"
            data-action=${action}
            data-extension=${extension.extension_id}
            ?loading=${this.busy === key}
            ?disabled=${!!this.busy}
            @click=${() => this.decide(extension, action)}
            >${ACTION_LABELS[action]}</sl-button
          >`
      )}
    </span>`;
  }

  private setFilter(key: keyof ComplianceFilters, event: Event): void {
    // Option values are URI-encoded: sl-select splits a value on spaces.
    const raw = String((event.target as HTMLSelectElement).value ?? '');
    let value = raw;
    try {
      value = decodeURIComponent(raw);
    } catch {
      // Values are always encoded here; an undecodable one is used as is.
    }
    this.filters = { ...this.filters, [key]: value || undefined };
  }

  private exportCsv(): void {
    const rows = this.register?.rows ?? [];
    const asOf = this.asOf;
    downloadBlob(
      new Blob([registerCsv(rows, asOf)], { type: 'text/csv' }),
      `compliance-register-${asOf.toISOString().slice(0, 19).replace(/:/g, '')}Z.csv`
    );
  }

  private renderTile(
    title: string,
    value: number | string,
    detail: unknown,
    testId: string
  ) {
    return html`<div class="content-card tile" data-testid=${testId}>
      <h3>${title}</h3>
      <span class="stat-value">${value}</span>
      <span class="stat-subtext">${detail}</span>
    </div>`;
  }

  private renderSummary() {
    const counts = this.counts;
    const summary = this.register?.summary;
    const reasons = Object.entries(summary?.findingsByReason ?? {}).sort(
      (a, b) => b[1] - a[1]
    );
    return html`<section class="section tiles" aria-label="Summary">
      ${
        summary
          ? html`
              ${this.renderTile(
                'Devices reporting',
                summary.devicesReporting,
                `${summary.devicesStale} stale · ${summary.devicesNeverReported} never reported`,
                'tile-devices'
              )}
              ${this.renderTile(
                'Agents onboarded',
                summary.agentsOnboarded,
                `${summary.agentsNotOnboarded} discovered, not onboarded`,
                'tile-agents'
              )}
            `
          : nothing
      }
      ${
        counts
          ? this.renderTile(
              'Extensions approved',
              counts.approved,
              `${counts.unapproved} unapproved · ${counts.unknown} not decided`,
              'tile-extensions'
            )
          : nothing
      }
      ${
        this.enforcement
          ? this.renderTile(
              'Enforcement delivered',
              this.enforcement.enabled
                ? `${this.enforcement.delivered_current} of ${this.enforcement.governed_devices}`
                : 'Off',
              this.enforcement.enabled
                ? `${this.enforcement.not_delivered} not delivered · ${this.enforcement.stale} on an older revision`
                : 'Unapproved extensions are recorded, not blocked',
              'tile-enforcement'
            )
          : nothing
      }
      ${
        summary
          ? this.renderTile(
              'Open findings',
              summary.openFindings,
              reasons.length
                ? reasons
                    .map(
                      ([reason, n]) =>
                        `${n} ${reasonLabel(reason).toLowerCase()}`
                    )
                    .join(' · ')
                : 'None open',
              'tile-findings'
            )
          : nothing
      }
    </section>`;
  }

  private renderRegister() {
    const register = this.register;
    if (!register) return nothing;
    const all = register.rows;
    const rows = filterRows(all, this.filters);
    const people = [...new Set(all.map((r) => r.person))].sort((a, b) =>
      a === UNASSIGNED ? 1 : b === UNASSIGNED ? -1 : a.localeCompare(b)
    );
    const devices: [string, string][] = [
      ...new Map(all.map((r) => [r.deviceKey || NO_DEVICE, r.device])),
    ];
    const agents = [...new Set(all.flatMap((r) => r.agentKinds))].sort();
    const reasons = [...new Set(all.flatMap((r) => r.reasons))].sort();
    const select = (
      key: keyof ComplianceFilters,
      label: string,
      options: [string, string][]
    ) =>
      html`<sl-select
        size="small"
        clearable
        placeholder=${label}
        aria-label=${label}
        data-filter=${key}
        value=${encodeURIComponent(this.filters[key] ?? '')}
        @sl-change=${(e: Event) => this.setFilter(key, e)}
      >
        ${options.map(
          ([value, text]) =>
            html`<sl-option value=${encodeURIComponent(value)}
              >${text}</sl-option
            >`
        )}
      </sl-select>`;
    return html`<section
      class="section content-card"
      id=${SECTION_IDS.outOfPolicy}
      aria-labelledby="oop"
    >
      <div class="card-header-with-action">
        <h2 id="oop">Out of policy now</h2>
        <sl-button
          size="small"
          data-testid="export-csv"
          @click=${this.exportCsv}
          >Export CSV</sl-button
        >
      </div>
      <p class="honesty" data-testid="honesty">${REPORTED_NOT_ATTESTED}</p>
      <div class="bar">
        ${select(
          'person',
          'All people',
          people.map((p) => [p, p])
        )}
        ${select('device', 'All devices', devices)}
        ${select(
          'agent',
          'All agents',
          agents.map((a) => [a, agentLabel(a)])
        )}
        ${select(
          'reason',
          'All reasons',
          reasons.map((r) => [r, reasonLabel(r)])
        )}
        <span class="count" aria-live="polite" data-testid="row-count"
          >${
            rows.length === all.length
              ? `${all.length} ${all.length === 1 ? 'row' : 'rows'}`
              : `${rows.length} of ${all.length} rows`
          }</span
        >
      </div>
      ${
        register.truncated
          ? html`<p class="meta" role="status" data-testid="truncated">
              Showing the first ${register.devicesShown} of
              ${register.devicesTotal} devices. Summary counts and rows cover
              the devices shown.
            </p>`
          : nothing
      }
      ${
        rows.length === 0
          ? html`<div class="empty-state" data-testid="empty">
              ${
                all.length > 0
                  ? 'No rows match these filters.'
                  : register.truncated
                    ? 'Nothing is out of policy on the devices shown.'
                    : EMPTY_REGISTER
              }
            </div>`
          : html`<div class="table-scroll">
              <table class="styled-table" data-testid="register">
                <thead>
                  <tr>
                    <th scope="col">Person</th>
                    <th scope="col">Device</th>
                    <th scope="col">Agent</th>
                    <th scope="col">Extensions</th>
                    <th scope="col">Reason</th>
                    <th scope="col" aria-sort="ascending">Since</th>
                    <th scope="col">Last report</th>
                    <th scope="col">
                      <span class="visually-hidden">Open</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  ${rows.map(
                    (row) =>
                      html`<tr>
                        <td>${row.person}</td>
                        <td>
                          ${
                            row.deviceKey
                              ? html`<a href=${fleetHref(row.deviceKey)}
                                  >${row.device}</a
                                >`
                              : row.device
                          }
                        </td>
                        <td>
                          ${row.agentKinds.map(agentLabel).join(', ') || '—'}
                        </td>
                        <td>
                          ${
                            row.extensionFindings.length
                              ? row.extensionFindings.map(
                                  (ref) =>
                                    html`<span class="extension"
                                      >${ref.extension_id}
                                      <span class="sub"
                                        >${ref.extension_kind}</span
                                      >${this.renderActions(ref)}</span
                                    >`
                                )
                              : row.extensions.length
                                ? row.extensions.join(', ')
                                : html`<span class="meta">—</span>`
                          }
                        </td>
                        <td>
                          <span class="chips"
                            >${row.reasons.map(
                              (reason) =>
                                html`<sl-badge
                                  class="chip"
                                  pill
                                  variant="warning"
                                  >${reasonLabel(reason)}</sl-badge
                                >`
                            )}</span
                          >
                        </td>
                        <td class="nowrap">${relativeTime(row.since)}</td>
                        <td class="nowrap">
                          ${relativeTime(row.lastReport, 'Never')}
                        </td>
                        <td><a href=${row.decideHref}>Open</a></td>
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
      }
    </section>`;
  }

  /**
   * What a single person can act on without the device fleet: extensions
   * marked Unapproved that devices still report, and discovered agents
   * nobody has onboarded or ignored. On a fleet edition the register above
   * carries the extensions, so only the agents are listed here.
   */
  private renderActionable() {
    const pending = this.team ? [] : this.pending;
    const candidates = this.candidates;
    if (this.team && candidates.length === 0) return nothing;
    return html`<section
      class="section content-card"
      id=${this.team ? 'discovered-agents' : SECTION_IDS.outOfPolicy}
      aria-labelledby="actionable"
      data-testid="actionable"
    >
      <h2 id="actionable">
        ${this.team ? 'Discovered agents not onboarded' : 'Out of policy now'}
      </h2>
      ${
        this.truncatedLists.length
          ? html`<p
              class="meta"
              role="status"
              data-testid="actionable-truncated"
            >
              Showing the first rows only. See every
              ${this.truncatedLists
                .map((list) =>
                  list === 'extensions'
                    ? html`<a href="/console/agents?section=extensions"
                        >unapproved extension</a
                      >`
                    : html`<a href="/console/agents#not-yet-governed"
                        >discovered agent</a
                      >`
                )
                .reduce(
                  (acc: unknown[], link, i) =>
                    i ? [...acc, ' and ', link] : [link],
                  []
                )}.
            </p>`
          : nothing
      }
      ${
        pending.length === 0 && candidates.length === 0
          ? html`<div class="empty-state" data-testid="empty">
              ${EMPTY_REGISTER}
            </div>`
          : html`<div class="table-scroll">
              <table class="styled-table" data-testid="actionable-table">
                <thead>
                  <tr>
                    <th scope="col">What</th>
                    <th scope="col">Reason</th>
                    <th scope="col">Since</th>
                    <th scope="col">
                      <span class="visually-hidden">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  ${pending.map(
                    (ext) =>
                      html`<tr data-pending=${ext.extension_id}>
                        <td>
                          ${ext.extension_id}
                          <span class="sub"
                            >${ext.extension_kind} ·
                            ${agentLabel(ext.agent_kind)}</span
                          >
                        </td>
                        <td>
                          <sl-badge class="chip" pill variant="warning"
                            >Unapproved, still installed</sl-badge
                          >
                        </td>
                        <td class="nowrap meta">—</td>
                        <td>
                          ${this.renderActions(ext)}
                          <a href="/console/agents?section=extensions">Open</a>
                        </td>
                      </tr>`
                  )}
                  ${candidates.map(
                    (candidate) =>
                      html`<tr data-candidate=${candidate.id}>
                        <td>
                          ${agentLabel(candidate.agent_kind)}
                          <span class="sub"
                            >Device
                            ${candidate.workstation_fingerprint.slice(0, 8)}</span
                          >
                        </td>
                        <td>
                          <sl-badge class="chip" pill variant="warning"
                            >Discovered, not onboarded</sl-badge
                          >
                        </td>
                        <td class="nowrap">
                          ${relativeTime(candidate.first_seen_at)}
                        </td>
                        <td>
                          <span class="inline-actions">
                            <sl-copy-button
                              value=${onboardCommandFor(candidate)}
                              copy-label="Copy onboard command"
                              data-action="onboard"
                            ></sl-copy-button>
                            ${
                              this.canManage
                                ? html`<sl-button
                                    size="small"
                                    data-action="ignore"
                                    ?loading=${this.busy === candidate.id}
                                    ?disabled=${!!this.busy}
                                    @click=${() => this.ignore(candidate)}
                                    >Ignore</sl-button
                                  >`
                                : nothing
                            }
                            <a href="/console/agents#not-yet-governed">Open</a>
                          </span>
                        </td>
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
      }
    </section>`;
  }

  private renderDecisions() {
    return html`<section class="section content-card" aria-labelledby="recent">
      <h2 id="recent">Recent decisions</h2>
      ${
        this.decisions.length === 0
          ? html`<div class="empty-state" data-testid="no-decisions">
              No decisions recorded yet.
            </div>`
          : html`<div class="table-scroll">
              <table class="styled-table" data-testid="decisions">
                <thead>
                  <tr>
                    <th scope="col">Who</th>
                    <th scope="col">Extension</th>
                    <th scope="col">Decision</th>
                    <th scope="col">When</th>
                  </tr>
                </thead>
                <tbody>
                  ${this.decisions.map(
                    (event) =>
                      html`<tr>
                        <td>${event.decided_by ?? 'Removed user'}</td>
                        <td>
                          ${event.extension_id}
                          <span class="sub"
                            >${event.extension_kind} ·
                            ${agentLabel(event.agent_kind)}</span
                          >
                        </td>
                        <td>
                          ${decisionText(event)}
                          ${
                            event.note
                              ? html`<span class="sub">${event.note}</span>`
                              : nothing
                          }
                        </td>
                        <td>${relativeTime(event.created_at)}</td>
                      </tr>`
                  )}
                </tbody>
              </table>
            </div>`
      }
    </section>`;
  }

  render() {
    return html`
      <view-header
        headerText="Compliance"
        description="The policies your agents follow, what is out of policy now, and who decided what."
        width="wide"
      ></view-header>
      <div class="column-layout wide">
        <div class="main-column">
          <compliance-policy-settings
            class="section"
            @settings-loaded=${this.onSettingsLoaded}
            @compliance-settings-changed=${() => this.load()}
          ></compliance-policy-settings>
          ${
            this.loading
              ? html`<sl-spinner></sl-spinner>`
              : this.error
                ? html`<sl-alert variant="danger" open data-testid="error"
                    >${this.error}
                    <sl-button size="small" @click=${() => this.load()}
                      >Retry</sl-button
                    ></sl-alert
                  >`
                : html`
                    ${this.renderSummary()} ${this.renderRegister()}
                    ${this.renderActionable()} ${this.renderDecisions()}
                  `
          }
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'compliance-view': ComplianceView;
  }
}
