import { disclose } from '../../../console-motion';
import { currentConsoleSession } from '../../../console-session';
import { isNewConsole } from '../../../utils/console-preferences';
import { readPinOptions, pinControl } from '../../../components/pin-view';
import {
  mountReports,
  reportStyles,
  ReportsPage,
  day,
  selectField,
} from '../reports-page';
import { badge, recordRead } from '../record-list';
import type { ConsoleSession } from '../../../console-session';
import { consoleHref } from '../../../console-route-aliases';
import { claimedBadge, claimedName } from '../../../utils/claimed-identity';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import {
  complianceHref,
  shortHash,
} from '../../../components/compliance-detail-parts';
import { customElement, property, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/input/input.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/tab/tab.js';
import '@shoelace-style/shoelace/dist/components/tab-group/tab-group.js';
import '../../../components/view-header.ts';
import '../../../components/compliance-policy-settings';
import { loadedCell } from '../../../components/extension-inventory';
import type { CompliancePolicySettings } from '../../../components/compliance-policy-settings';
import { confirmDialog, showToast } from '../../../components/confirm-dialog';
import {
  approveDialog,
  type ApproveDialogOptions,
  type ApproveDialogResult,
} from '../../../components/extension-approve-dialog';
import { updateDiscoveryCandidate } from '../../../api';
import {
  extensionScopeLabel,
  extensionAccess,
  getCurrentHashes,
  getExtensionDevices,
  getExtensions,
  setBulkExtensionApproval,
  setExtensionApproval,
  type ApproveOptions,
  type ExtensionAggregate,
  type ExtensionFilters,
  type ExtensionKey,
  type InstalledExtension,
} from '../../../extension-inventory-api';
import {
  describeAgentPolicy,
  getAgentDecisions,
  getAgentInventory,
  parseVersionList,
  setAgentApproval,
  type AgentApprovalState,
  type AgentInventory,
  type AgentPolicyUpdate,
  type AgentTypeUse,
  type ReportSource,
} from '../../../agent-approval-api';
import {
  EXTENSION_BLOCKING_TEXT,
  SECTION_IDS,
  changedContentConsequence,
  extensionBlockingOff,
  type ChangedContentMode,
} from '../../../compliance-settings';
import { loadExtensionMode } from '../../../extension-mode-api';
import {
  deviceContext,
  deviceHref,
  deviceName,
  extensionHref,
  getDiscoveryDevices,
  isFingerprint,
  indexDirectory,
  personHref,
  type DevicePerson,
  type DiscoveryDevice,
  type DiscoveryDeviceList,
} from '../../../discovery-devices-api';
import consoleStyles from '../../../styles/console-styles.css?inline';
import { tableScrollStyles } from '../../../styles/table-scroll';
import { relativeTime } from '../../../utils/relative-time';
import { cliInstallCommand } from '../../../utils/cli-install';
import { downloadBlob } from '../../../utils/records-format';
import {
  fleetAccess,
  getDeviceFleet,
  getFleetFindings,
} from '../../../device-fleet-api';
import {
  getDeliverySummary,
  getEnforcementPolicy,
  type DeliverySummary,
} from '../../../extension-enforcement-api';
import {
  EXTENSION_STATES,
  SORT_LABELS,
  agentOptions,
  VERDICTS,
  agentDecisionRow,
  agentItem,
  agentLabel,
  buildRegister,
  decisionsCsv,
  extensionDecisionRow,
  extensionItem,
  extensionKindLabel,
  filterItems,
  getExtensionDecisions,
  getExtensionStateCounts,
  itemReasonLabel,
  itemsCsv,
  exportPartialNote,
  type ItemNames,
  mergeDecisions,
  sortItems,
  type ComplianceItem,
  type ComplianceSummary,
  type DecisionRow,
  type ExtensionStateCounts,
  type ItemFilters,
  type ItemSort,
  type Verdict,
} from '../../../compliance-api';

/**
 * Names whatever actually sent the reports.
 *
 * @param sources Reporters from the agent inventory; absent or empty when
 *   the server does not say, which reads as either reporter.
 * @returns "the Preloop CLI", "the Claude Code plugin", or both.
 */
export function reporterLabel(sources: readonly ReportSource[] = []): string {
  const cli = sources.includes('cli');
  const plugin = sources.includes('claude_code_plugin');
  if (cli && !plugin) return 'the Preloop CLI';
  if (plugin && !cli) return 'the Claude Code plugin';
  return 'the Preloop CLI or the Claude Code plugin';
}

/** Shown under the title; the rows are self-reported, never attested. */
export function reportedNotAttested(
  sources: readonly ReportSource[] = []
): string {
  return `Everything here is what ${reporterLabel(sources)} on each device reported. It is not attested.`;
}
export const AGENT_POLICY_NOT_ENFORCED =
  'Recorded and shown. Preloop does not stop an agent you mark not allowed from running.';
/** Extension rows read per state and page. */
export const PAGE_SIZE = 200;
/** Rows drawn at once; Show more adds this many. */
export const ROWS_SHOWN = 25;

type Decision = 'approve' | 'disallow';

/** Device-fleet counts, and whether they cover only the first fleet page. */
export interface FleetCoverage {
  summary: ComplianceSummary;
  truncated: boolean;
  devicesShown: number;
  devicesTotal: number;
}

/** A page of extension aggregates for one effective state. */
export interface ExtensionSlice {
  items: ExtensionAggregate[];
  next_cursor: string | null;
}

/** Reads and writes the page uses; tests replace them. */
export interface ComplianceDeps {
  access: () => Promise<{ view: boolean; manage: boolean }>;
  team: () => Promise<boolean>;
  extensions: (
    state: string,
    filters: Pick<
      ExtensionFilters,
      'q' | 'agent_kind' | 'extension_kind' | 'approval_mode'
    >,
    cursor?: string
  ) => Promise<ExtensionSlice>;
  extensionDevices: (
    row: ExtensionKey
  ) => Promise<{ items: InstalledExtension[]; next_cursor: string | null }>;
  agents: () => Promise<AgentInventory>;
  /** Every reporting device with its name and people. */
  directory: () => Promise<DiscoveryDeviceList>;
  counts: () => Promise<ExtensionStateCounts>;
  decisions: () => Promise<DecisionRow[]>;
  enforcement: () => Promise<EnforcementState | null>;
  fleetSummary: () => Promise<FleetCoverage | null>;
  setExtensions: (
    rows: ExtensionKey[],
    state: 'approved' | 'unapproved',
    options?: ApproveOptions
  ) => Promise<void>;
  /** Hashes a single Approve would pin now. */
  currentHashes: (row: ExtensionKey) => Promise<string[]>;
  /** "Unapproved extensions", for what a changed version does. */
  extensionMode: () => Promise<ChangedContentMode>;
  askApprove: (
    options: ApproveDialogOptions
  ) => Promise<ApproveDialogResult | null>;
  setAgent: (kind: string, update: AgentPolicyUpdate) => Promise<unknown>;
  ignoreCandidate: (id: string) => Promise<unknown>;
  confirm: (
    title: string,
    message: string,
    label: string,
    rememberKey?: string
  ) => Promise<boolean>;
}

/**
 * How Claude Code extensions are enforced, one entry per mechanism.
 *
 * Runtime denial is the Preloop hook refusing calls to unapproved
 * extensions; the managed overlay is the settings file delivered to devices.
 * Either can be on without the other, so the card states both.
 */
export interface EnforcementState {
  /** Whether the hook denies unapproved calls; null when it did not load. */
  runtimeDenial: boolean | null;
  /** Overlay delivery across devices; null when it did not load. */
  delivery: DeliverySummary | null;
}

export const defaultDeps: ComplianceDeps = {
  access: extensionAccess,
  team: async () => (await fleetAccess()).view,
  extensions: async (state, filters, cursor) => {
    const page = await getExtensions({
      ...filters,
      state: state as ExtensionFilters['state'],
      ...(cursor ? { cursor } : {}),
    });
    return {
      items: page.items as ExtensionAggregate[],
      next_cursor: page.next_cursor,
    };
  },
  extensionDevices: async (row) => {
    const page = await getExtensionDevices(row);
    return {
      items: page.items as InstalledExtension[],
      next_cursor: page.next_cursor,
    };
  },
  agents: getAgentInventory,
  directory: () => getDiscoveryDevices(),
  counts: getExtensionStateCounts,
  decisions: async () => {
    const [extensions, agents] = await Promise.all([
      getExtensionDecisions(50),
      getAgentDecisions(50),
    ]);
    return mergeDecisions([
      ...extensions.map(extensionDecisionRow),
      ...agents.map(agentDecisionRow),
    ]).slice(0, 50);
  },
  enforcement: async () => {
    const [policy, delivery] = await Promise.all([
      getEnforcementPolicy().catch(() => null),
      getDeliverySummary().catch(() => null),
    ]);
    if (!policy && !delivery) return null;
    return {
      runtimeDenial: policy
        ? !!policy.options.deny_unapproved_at_runtime
        : null,
      delivery,
    };
  },
  fleetSummary: async () => {
    const [fleet, findings] = await Promise.all([
      getDeviceFleet(),
      getFleetFindings(),
    ]);
    const register = buildRegister(fleet, findings.items);
    return {
      summary: register.summary,
      truncated: register.truncated,
      devicesShown: register.devicesShown,
      devicesTotal: register.devicesTotal,
    };
  },
  setExtensions: async (rows, state, options) => {
    if (rows.length === 1)
      await setExtensionApproval(
        rows[0],
        state === 'approved' ? 'approved' : 'unapproved',
        undefined,
        options
      );
    else await setBulkExtensionApproval(rows, state);
  },
  currentHashes: getCurrentHashes,
  askApprove: approveDialog,
  extensionMode: loadExtensionMode,
  setAgent: setAgentApproval,
  ignoreCandidate: (id) => updateDiscoveryCandidate(id, 'ignored'),
  confirm: (title, message, confirmLabel, rememberKey) =>
    confirmDialog({ title, message, confirmLabel, rememberKey }),
};

const TAB_IDS: Record<Verdict, string> = {
  needs_decision: 'needs-decision',
  not_allowed: 'not-allowed',
  approved: 'approved',
};

/** Inline names per cell before "N more". */
const NAMES_INLINE = 3;

/** The policy an agent type gets when only its state changes. */
export function agentUpdate(
  agent: Pick<AgentTypeUse, 'decision'>,
  approval_state: AgentApprovalState
): AgentPolicyUpdate {
  const keep = approval_state === 'approved' ? agent.decision : null;
  return {
    approval_state,
    min_version: keep?.min_version ?? null,
    blocked_versions: keep?.blocked_versions ?? [],
    note: agent.decision?.note ?? null,
  };
}

@customElement('compliance-view')
export class ComplianceView extends LitElement {
  @property({ attribute: false }) deps: ComplianceDeps = defaultDeps;

  @state() private loading = true;
  @state() private error: string | null = null;
  @state() private canView = false;
  @state() private canManage = false;
  @state() private tab: Verdict = 'needs_decision';
  @state() private filters: ItemFilters = {};
  @state() private sort: ItemSort = 'devices';
  @state() private directory = indexDirectory([]);
  /** The server capped the device list, so some names are missing. */
  @state() private directoryTruncated = false;
  /** Agents on any row loaded so far, so filtering keeps the other options. */
  private seenAgents = new Set<string>();
  /** Cells whose "N more" list is open, keyed `${item}:${devices|people}`. */
  @state() private namesOpen = new Set<string>();
  @state() private slices: Record<string, ExtensionSlice> = {};
  @state() private listLoading = false;
  @state() private agents: AgentInventory | null = null;
  @state() private counts: ExtensionStateCounts | null = null;
  @state() private decisions: DecisionRow[] = [];
  @state() private enforcement: EnforcementState | null = null;
  @state() private fleet: FleetCoverage | null = null;
  /** Parts of the page whose request failed, so absence is not implied. */
  @state() private failed: Array<
    'agents' | 'decisions' | 'list' | 'directory'
  > = [];
  @state() private selected = new Set<string>();
  @state() private expanded: string | null = null;
  @state() private devices: Record<string, InstalledExtension[] | 'loading'> =
    {};
  @state() private drafts: Record<string, AgentPolicyUpdate> = {};
  @state() private busy = '';
  @state() private asOf = new Date();
  @state() private shown = ROWS_SHOWN;
  private searchTimer: ReturnType<typeof setTimeout> | undefined;
  private listToken = 0;
  /** Latest enforcement read; an older one never overwrites a newer one. */
  private enforcementToken = 0;
  private settingsReady = false;
  private dataReady = false;

  private reports?: ComplianceChecks;
  static styles = [
    reportStyles,
    tableScrollStyles,
    [
      unsafeCSS(consoleStyles),
      css`
        .section {
          margin-bottom: var(--sl-spacing-large);
        }
        h2 {
          font-size: var(--console-text-card-title);
          margin: 0 0 var(--sl-spacing-small);
        }
        .meta,
        .honesty {
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .honesty {
          margin: calc(-1 * var(--sl-spacing-small)) 0 var(--sl-spacing-large);
        }
        .first-run h2 {
          margin-top: 0;
        }
        .first-run .command {
          display: flex;
          align-items: center;
          gap: var(--sl-spacing-x-small);
          background: var(--console-page);
          border-radius: var(--sl-border-radius-medium);
          padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
          margin: var(--sl-spacing-medium) 0;
          font-size: var(--console-text-meta);
        }
        .first-run .command code {
          flex: 1;
          overflow-wrap: anywhere;
        }
        .first-run a {
          color: var(--console-link-color);
        }
        .strip {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(11rem, 1fr));
          gap: var(--sl-spacing-medium);
          margin-bottom: var(--sl-spacing-large);
        }
        .stat {
          all: unset;
          display: block;
          cursor: pointer;
          padding: var(--sl-spacing-small) 0;
          border-radius: var(--sl-border-radius-medium);
        }
        .stat:focus-visible {
          outline: var(--sl-focus-ring);
        }
        .stat[aria-pressed='true'] .stat-label {
          color: var(--console-link-color);
        }
        div.stat {
          cursor: default;
        }
        .stat-label {
          display: block;
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
          font-weight: 500;
        }
        .stat-value {
          display: block;
          font-size: var(--console-stat-value);
          font-weight: 600;
        }
        .stat-line {
          display: block;
          font-size: var(--console-text-body);
        }
        .stat-sub {
          display: block;
          font-size: var(--console-text-meta);
          color: var(--console-meta-color);
        }
        .bar {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: var(--sl-spacing-small);
          margin: var(--sl-spacing-medium) 0;
        }
        .bar sl-input {
          flex: 1 1 14rem;
          max-width: 22rem;
        }
        .bar sl-select {
          min-width: 10rem;
        }
        .bar .count {
          margin-left: auto;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .bulk {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: var(--sl-spacing-small);
          min-height: 2rem;
          margin-bottom: var(--sl-spacing-x-small);
        }
        td .sub {
          display: block;
          color: var(--console-meta-color);
          font-size: var(--console-text-meta);
        }
        .num {
          text-align: right;
          font-variant-numeric: tabular-nums;
        }
        .nowrap {
          white-space: nowrap;
        }
        .toggle {
          all: unset;
          cursor: pointer;
          font-weight: 500;
          color: var(--console-link-color);
        }
        .toggle:focus-visible,
        .sort:focus-visible,
        .more-names:focus-visible {
          outline: var(--sl-focus-ring);
        }
        .name-cell {
          min-width: 12rem;
        }
        .item-link {
          font-weight: 500;
          color: var(--console-link-color);
          text-decoration: none;
        }
        .item-link:hover,
        .names a:hover {
          text-decoration: underline;
        }
        .sort {
          all: unset;
          cursor: pointer;
          font: inherit;
          color: inherit;
          white-space: nowrap;
        }
        .names {
          list-style: none;
          margin: 0;
          padding: 0;
          display: flex;
          flex-direction: column;
          gap: 2px;
          min-width: 9rem;
        }
        .names a {
          display: inline-block;
          max-width: 13rem;
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
          vertical-align: bottom;
          color: var(--console-link-color);
          text-decoration: none;
        }
        .more-names {
          all: unset;
          cursor: pointer;
          color: var(--console-meta-color);
          font-size: var(--sl-font-size-small);
          text-decoration: underline dotted;
        }
        .toggle .caret {
          display: inline-block;
          width: 1em;
          color: var(--console-meta-color);
        }
        .actions {
          display: inline-flex;
          flex-wrap: wrap;
          gap: var(--sl-spacing-2x-small);
          justify-content: flex-end;
        }
        /* Row decisions stack, so the column a lead acts in stays on screen
           at 1440 instead of past the right edge of the table. */
        td.row-actions {
          width: 1%;
        }
        td.row-actions .actions {
          flex-direction: column;
          align-items: stretch;
        }
        .drill td {
          padding-top: 0;
        }
        .drill table {
          width: 100%;
          font-size: var(--console-text-meta);
          border-collapse: collapse;
        }
        .drill th,
        .drill td.cell {
          text-align: left;
          padding: var(--sl-spacing-2x-small) var(--sl-spacing-small);
          font-weight: 400;
          color: var(--console-meta-color);
        }
        .drill td.cell {
          color: inherit;
          border-top: 1px solid var(--console-hairline);
        }
        .policy input {
          font: inherit;
        }
        .policy sl-input {
          min-width: 7rem;
        }
        .policy sl-select {
          min-width: 9rem;
        }
        .more {
          display: flex;
          justify-content: center;
          margin-top: var(--sl-spacing-medium);
        }
        .visually-hidden {
          position: absolute;
          width: 1px;
          height: 1px;
          overflow: hidden;
          clip: rect(0 0 0 0);
          white-space: nowrap;
        }
        sl-tab sl-badge {
          margin-left: var(--sl-spacing-x-small);
        }
        [id] {
          scroll-margin-top: var(--sl-spacing-large);
        }
        /* Versions per device are in the open row; the summary column goes
           first when the table would otherwise push its actions off screen. */
        @media (max-width: 1500px) {
          .hide-medium {
            display: none;
          }
        }
        /* The page column, not the window, decides what fits: with the
           side navigation open a 1440px window leaves the table ~1125px,
           which pushed First seen and the row actions past its edge. The
           name lists narrow (full names stay in their title) so every
           column fits; anything wider still scrolls inside .table-scroll. */
        .inventory-scroll {
          container-type: inline-size;
        }
        .inventory-scroll th {
          white-space: nowrap;
        }
        @container (max-width: 1240px) {
          .inventory-scroll .styled-table > * > tr > th,
          .inventory-scroll .styled-table > * > tr > td {
            padding-left: var(--sl-spacing-x-small);
            padding-right: var(--sl-spacing-x-small);
          }
          .inventory-scroll .names {
            min-width: 7rem;
          }
          .inventory-scroll .names a {
            max-width: 9rem;
          }
        }
        @media (max-width: 640px) {
          .hide-narrow {
            display: none;
          }
          .bar sl-input {
            max-width: none;
          }
          .strip {
            grid-template-columns: 1fr 1fr;
            gap: var(--sl-spacing-small) var(--sl-spacing-medium);
          }
        }
      `,
    ],
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.startReport();
  }
  private reportPath = '';
  onAfterEnter(): void {
    if (this.reportPath !== location.search && this.isConnected) {
      this.reports?.disconnect();
      this.reports = undefined;
      document.removeEventListener('visibilitychange', this.refreshOnReturn);
      this.startReport();
      this.requestUpdate();
    }
  }
  private startReport(): void {
    this.reportPath = location.search;
    const legacy = () => {
      const params = new URLSearchParams(window.location.search);
      const tab = params.get('tab');
      const kind = params.get('kind');
      this.filters = {
        q:
          typeof history.state?.complianceQuery === 'string'
            ? history.state.complianceQuery
            : undefined,
        agent: params.get('agent') || undefined,
        kind:
          kind &&
          [
            'agent',
            'plugin',
            'skill',
            'mcp_server',
            'command',
            'subagent',
            'hook',
          ].includes(kind)
            ? kind
            : undefined,
        legacy: params.get('legacy') === '1' || undefined,
      };
      const sort = params.get('sort');
      if (sort && Object.keys(SORT_LABELS).includes(sort))
        this.sort = sort as ItemSort;
      const match = VERDICTS.find((v) => TAB_IDS[v.key] === tab);
      if (match) this.tab = match.key;
      document.addEventListener('visibilitychange', this.refreshOnReturn);
      void this.load();
    };
    if (
      ['inventory', 'tab', 'agent', 'kind', 'legacy', 'sort'].some((k) =>
        new URLSearchParams(location.search).has(k)
      ) ||
      location.hash
    ) {
      legacy();
      return;
    }
    mountReports(
      this,
      (session) => {
        this.reports = new ComplianceChecks(this, session);
      },
      legacy
    );
  }

  disconnectedCallback(): void {
    this.reports?.disconnect();
    this.reports = undefined;
    super.disconnectedCallback();
    clearTimeout(this.searchTimer);
    document.removeEventListener('visibilitychange', this.refreshOnReturn);
  }

  /**
   * Re-read the enforcement state when the tab becomes visible again: the
   * blocking options can change in another tab or through the API, and the
   * summary must not keep showing the old mode.
   */
  private refreshOnReturn = (): void => {
    if (document.visibilityState !== 'visible' || !this.canView) return;
    const token = ++this.enforcementToken;
    void this.deps
      .enforcement()
      .then((enforcement) => {
        if (token === this.enforcementToken) this.enforcement = enforcement;
      })
      .catch(() => undefined);
  };

  private async load(): Promise<void> {
    this.loading = true;
    this.error = null;
    try {
      const [access, team] = await Promise.all([
        this.deps.access().catch(() => ({ view: false, manage: false })),
        this.deps.team().catch(() => false),
      ]);
      this.canView = access.view;
      this.canManage = access.manage;
      if (access.view) {
        const failed: Array<'agents' | 'decisions' | 'directory'> = [];
        const enforcementToken = ++this.enforcementToken;
        const [counts, agents, decisions, enforcement, fleet, directory] =
          await Promise.all([
            this.deps.counts(),
            this.deps.agents().catch(() => {
              failed.push('agents');
              return null;
            }),
            this.deps.decisions().catch(() => {
              failed.push('decisions');
              return [];
            }),
            this.deps.enforcement(),
            team
              ? this.deps.fleetSummary().catch(() => null)
              : Promise.resolve(null),
            this.deps.directory().catch((): DiscoveryDeviceList => {
              failed.push('directory');
              return { items: [], versions_visible: false };
            }),
          ]);
        this.directory = indexDirectory(directory.items);
        this.directoryTruncated = !!directory.truncated;
        this.counts = counts;
        this.agents = agents;
        this.decisions = decisions;
        if (enforcementToken === this.enforcementToken) {
          this.enforcement = enforcement;
        }
        this.fleet = fleet;
        this.failed = failed;
        await this.loadList();
      }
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

  /** Read the first page of every extension state the tab covers. */
  private async loadList(): Promise<void> {
    const token = ++this.listToken;
    this.listLoading = true;
    this.selected = new Set();
    this.expanded = null;
    this.shown = ROWS_SHOWN;
    // Never show the previous tab's rows under the new one.
    this.slices = {};
    this.failed = this.failed.filter((f) => f !== 'list');
    try {
      if (this.filters.type === 'agent') return;
      const filters = this.serverFilters();
      const states = EXTENSION_STATES[this.tab];
      const pages = await Promise.all(
        states.map((s) => this.deps.extensions(s, filters))
      );
      if (token !== this.listToken) return;
      this.setSlices(Object.fromEntries(states.map((s, i) => [s, pages[i]])));
    } catch {
      if (token === this.listToken) this.failed = [...this.failed, 'list'];
    } finally {
      if (token === this.listToken) this.listLoading = false;
    }
  }

  private async loadMore(): Promise<void> {
    const token = this.listToken;
    this.listLoading = true;
    try {
      const filters = this.serverFilters();
      const next = { ...this.slices };
      await Promise.all(
        Object.entries(this.slices)
          .filter(([, slice]) => slice.next_cursor)
          .map(async ([s, slice]) => {
            const page = await this.deps.extensions(
              s,
              filters,
              slice.next_cursor ?? undefined
            );
            next[s] = {
              items: [...slice.items, ...page.items],
              next_cursor: page.next_cursor,
            };
          })
      );
      if (token === this.listToken) this.setSlices(next);
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'More rows could not load.',
        'danger'
      );
    } finally {
      if (token === this.listToken) this.listLoading = false;
    }
  }

  private setSlices(next: Record<string, ExtensionSlice>): void {
    for (const slice of Object.values(next))
      for (const row of slice.items) this.seenAgents.add(row.agent_kind);
    this.slices = next;
  }

  private serverFilters(): Pick<
    ExtensionFilters,
    'q' | 'agent_kind' | 'extension_kind' | 'approval_mode'
  > {
    const kind = this.filters.kind;
    return {
      ...(this.filters.legacy
        ? { approval_mode: 'legacy_any_version' as const }
        : {}),
      ...(this.filters.q?.trim() ? { q: this.filters.q.trim() } : {}),
      ...(this.filters.agent ? { agent_kind: this.filters.agent } : {}),
      ...(kind && kind !== 'agent'
        ? { extension_kind: kind as ExtensionFilters['extension_kind'] }
        : {}),
    };
  }

  /** Every row of the current tab, filtered and sorted. */
  private items(): ComplianceItem[] {
    const extensions = Object.values(this.slices).flatMap((slice) =>
      slice.items.map(extensionItem)
    );
    const agents =
      this.filters.legacy ||
      this.filters.type === 'extension' ||
      (this.filters.kind && this.filters.kind !== 'agent')
        ? []
        : (this.agents?.items ?? [])
            .filter((a) => a.verdict === this.tab)
            .map(agentItem);
    const unique = new Map(
      [...agents, ...extensions].map((item) => [item.key, item])
    );
    return sortItems(
      filterItems([...unique.values()], {
        ...this.filters,
        // The server already applied these to extensions.
        kind: this.filters.kind === 'agent' ? 'agent' : undefined,
      }),
      this.sort
    );
  }

  private hasMore(): boolean {
    return Object.values(this.slices).some((s) => s.next_cursor);
  }

  /**
   * Nothing has ever been reported: no agent type, nothing in any tab, and
   * every request answered. Five zeros and two empty tables say nothing a
   * new account can act on, so the page shows how data gets here instead.
   */
  private nothingReported(): boolean {
    if (this.failed.length || !this.agents || !this.counts) return false;
    return (
      this.agents.items.length === 0 &&
      VERDICTS.every((v) => this.tabCount(v.key) === 0)
    );
  }

  private renderNothingReported() {
    const command = cliInstallCommand();
    return html`<section
      class="section content-card first-run"
      data-testid="nothing-reported"
      aria-labelledby="first-run-title"
    >
      <h2 id="first-run-title">Nothing reported yet</h2>
      <p>
        This page lists the agents and extensions ${reporterLabel()} finds on
        each device, so you can approve them or mark them not allowed. Run the
        installer on a developer’s machine to see the first device here.
      </p>
      <div class="command">
        <code>${command}</code>
        <sl-copy-button
          value=${command}
          copy-label="Copy install command"
        ></sl-copy-button>
      </div>
      <p class="meta">
        On Claude Team or Enterprise, you can route every seat through Preloop
        without installing anything:
        <a href=${consoleHref('/console/settings/claude-organization')}
          >Claude organization</a
        >. Those seats show up in usage and tool calls; their extensions appear
        here once the CLI runs on the device.
        <a href=${consoleHref('/console/settings/device-fleet')}
          >Device fleet</a
        >
        shows which machines report.
      </p>
    </section>`;
  }

  private tabCount(verdict: Verdict): number | null {
    const agents = this.agents?.items.filter(
      (a) => a.verdict === verdict
    ).length;
    const c = this.counts;
    if (!c) return null;
    // Older servers send no per-tab split; their raw decision counts are the
    // closest reading (content-changed rows then count as approved).
    const ext =
      c.verdicts?.[verdict] ??
      (verdict === 'approved'
        ? c.approved
        : verdict === 'not_allowed'
          ? c.unapproved
          : c.unknown);
    return ext + (agents ?? 0);
  }

  private setTab(verdict: Verdict): void {
    if (verdict === this.tab) return;
    this.tab = verdict;
    const url = new URL(window.location.href);
    url.searchParams.set('tab', TAB_IDS[verdict]);
    window.history.replaceState(window.history.state, '', url);
    void this.loadList();
  }

  private saveList(): void {
    const url = new URL(location.href);
    const values = {
      agent: this.filters.agent,
      kind: this.filters.kind,
      legacy: this.filters.legacy ? '1' : '',
      sort: this.sort === 'devices' ? '' : this.sort,
    };
    for (const [key, value] of Object.entries(values)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(
      { ...history.state, complianceQuery: this.filters.q },
      '',
      url
    );
  }

  private setSort(key: ItemSort): void {
    this.sort = key;
    this.saveList();
  }

  private setFilter(key: keyof ItemFilters, value: string): void {
    this.filters = { ...this.filters, [key]: value || undefined };
    this.saveList();
    if (key === 'q') {
      clearTimeout(this.searchTimer);
      this.searchTimer = setTimeout(() => void this.loadList(), 250);
    } else void this.loadList();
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

  /* ---------------------------- decisions ---------------------------- */

  /** Pin the content an approval from before pinning runs today. */
  private async pinCurrent(item: ComplianceItem): Promise<void> {
    const row = item.extension as ExtensionKey | undefined;
    if (!row || !this.canManage || this.busy) return;
    const choice = await this.deps.askApprove({
      name: item.name,
      kind: row.extension_kind,
      extension: row,
      hashes: await this.deps.currentHashes(row),
      pinOnly: true,
      title: `Pin current content of ${item.name}`,
    });
    if (!choice) return;
    this.busy = 'bulk';
    try {
      await this.deps.setExtensions([row], 'approved', {
        contentScope: 'exact',
      });
      showToast(`Pinned the current content of ${item.name}.`, 'success');
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The content was not pinned.',
        'danger'
      );
    } finally {
      this.busy = '';
    }
  }

  private async decide(items: ComplianceItem[], action: Decision) {
    if (!this.canManage || this.busy || items.length === 0) return;
    const word = action === 'approve' ? 'Approve' : 'Mark not allowed';
    const what =
      items.length === 1
        ? `${items[0].name} (${items[0].context.split(' · ')[0]})`
        : `${items.length} items`;
    const scope =
      'for every device and person on this account. Agent types keep their version rules when approved.';
    const single =
      action === 'approve' && items.length === 1 ? items[0].extension : null;
    let options: ApproveOptions | undefined;
    if (single) {
      // One extension: say which content is pinned, or approve any version.
      const choice = await this.deps.askApprove({
        name: items[0].name,
        kind: single.extension_kind,
        extension: single as ExtensionKey,
        hashes: await this.deps.currentHashes(single as ExtensionKey),
        hasPins:
          single.approval_state === 'approved' &&
          single.approval_mode === 'pinned',
      });
      if (!choice) return;
      options = {
        contentScope: choice.scope,
        keepExistingPins: choice.keepExistingPins,
        ...(choice.scope === 'any' ? { note: choice.note } : {}),
      };
    } else if (
      !(await this.deps.confirm(
        `${word} ${what}?`,
        action === 'approve'
          ? `Approves ${what} ${scope} Each extension is pinned to the content its devices report now. ${changedContentConsequence(
              await this.deps.extensionMode().catch(() => null),
              items.flatMap((i) =>
                i.extension ? [i.extension.extension_kind] : []
              )
            )}`
          : `Marks ${what} not allowed ${scope}`,
        word,
        action === 'approve' && items.every((item) => item.agent)
          ? 'compliance:approve-agent-type'
          : undefined
      ))
    )
      return;
    this.busy = 'bulk';
    try {
      const extensions = items
        .map((i) => i.extension)
        .filter((e): e is NonNullable<ComplianceItem['extension']> => !!e)
        .map(
          (e) =>
            ({
              agent_kind: e.agent_kind,
              extension_kind: e.extension_kind,
              extension_id: e.extension_id,
              approval_state: e.approval_state,
            }) as ExtensionKey
        );
      if (extensions.length)
        await this.deps.setExtensions(
          extensions,
          action === 'approve' ? 'approved' : 'unapproved',
          options
        );
      for (const item of items)
        if (item.agent)
          await this.deps.setAgent(
            item.agentKind,
            agentUpdate(
              item.agent as AgentTypeUse,
              action === 'approve' ? 'approved' : 'unapproved'
            )
          );
      showToast(
        `${action === 'approve' ? 'Approved' : 'Marked not allowed'}: ${what}.`,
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

  private async saveAgentPolicy(agent: AgentTypeUse): Promise<void> {
    const draft = this.drafts[agent.agent_kind];
    if (!draft || !this.canManage || this.busy) return;
    this.busy = `policy:${agent.agent_kind}`;
    try {
      await this.deps.setAgent(agent.agent_kind, draft);
      const { [agent.agent_kind]: _saved, ...rest } = this.drafts;
      this.drafts = rest;
      showToast(
        `Saved the policy for ${agentLabel(agent.agent_kind)}.`,
        'success'
      );
      await this.load();
    } catch (error) {
      showToast(
        error instanceof Error ? error.message : 'The policy was not saved.',
        'danger'
      );
    } finally {
      this.busy = '';
    }
  }

  private draftFor(agent: AgentTypeUse): AgentPolicyUpdate {
    return (
      this.drafts[agent.agent_kind] ?? {
        approval_state: agent.decision?.approval_state ?? 'unknown',
        min_version: agent.decision?.min_version ?? null,
        blocked_versions: agent.decision?.blocked_versions ?? [],
        note: agent.decision?.note ?? null,
      }
    );
  }

  private editDraft(agent: AgentTypeUse, patch: Partial<AgentPolicyUpdate>) {
    this.drafts = {
      ...this.drafts,
      [agent.agent_kind]: { ...this.draftFor(agent), ...patch },
    };
  }

  private async ignore(id: string, kind: string): Promise<void> {
    if (!this.canManage || this.busy) return;
    if (
      !(await this.deps.confirm(
        'Ignore this agent?',
        `${agentLabel(kind)} on this device stops counting as an agent that needs onboarding. You can restore it from Agents.`,
        'Ignore'
      ))
    )
      return;
    this.busy = id;
    try {
      await this.deps.ignoreCandidate(id);
      showToast(`Ignored ${agentLabel(kind)} on one device.`, 'success');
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

  private async toggle(item: ComplianceItem): Promise<void> {
    if (this.expanded === item.key) {
      this.expanded = null;
      return;
    }
    this.expanded = item.key;
    if (item.extension && !this.devices[item.key]) {
      this.devices = { ...this.devices, [item.key]: 'loading' };
      try {
        const page = await this.deps.extensionDevices(
          item.extension as unknown as ExtensionKey
        );
        this.devices = { ...this.devices, [item.key]: page.items };
      } catch {
        const { [item.key]: _failed, ...rest } = this.devices;
        this.devices = rest;
        showToast('The devices for this item could not be loaded.', 'danger');
      }
    }
  }

  /** Pages read before an export; past this the file says it is partial. */
  static readonly EXPORT_PAGE_LIMIT = 50;

  private async exportItems(): Promise<void> {
    if (this.exportBlocked()) return;
    this.busy = 'export';
    let failedPage = false;
    const cursors = () =>
      JSON.stringify(Object.values(this.slices).map((s) => s.next_cursor));
    const stalled = (before: string) => cursors() === before;
    try {
      for (
        let i = 0;
        this.hasMore() && i < ComplianceView.EXPORT_PAGE_LIMIT;
        i++
      ) {
        const before = JSON.stringify(
          Object.values(this.slices).map((s) => s.next_cursor)
        );
        await this.loadMore();
        // loadMore reports its own error; stop rather than loop on it.
        if (stalled(before)) {
          failedPage = true;
          break;
        }
      }
    } finally {
      this.busy = '';
    }
    const items = this.items();
    const partial = exportPartialNote(
      items.length,
      failedPage ? 'failed' : this.hasMore() ? 'more' : 'complete',
      this.failed.includes('directory')
        ? 'failed'
        : this.directoryTruncated
          ? 'truncated'
          : 'complete'
    );
    downloadBlob(
      new Blob(
        [itemsCsv(items, this.asOf, partial, (item) => this.csvNames(item))],
        { type: 'text/csv' }
      ),
      `compliance-${TAB_IDS[this.tab]}-${this.stamp()}.csv`
    );
  }

  /** Device, person and enrolled-agent names for one CSV row. */
  private csvNames(item: ComplianceItem): ItemNames {
    const devices = this.namedDevices(item);
    const agents = new Map<string, string>();
    for (const device of devices) {
      for (const agent of device.agents) {
        if (agent.agent_kind !== item.agentKind) continue;
        for (const e of agent.enrolled ?? []) {
          agents.set(e.id, e.role ? `${e.name} (${e.role})` : e.name);
        }
      }
    }
    return {
      devices: devices.map((d) => d.name ?? d.fingerprint.slice(0, 12)),
      people: this.namedPeople(item).map((p) => claimedName(p.name, p.claimed)),
      agents: [...agents.values()],
    };
  }

  /** An export after a failed load would be incomplete without saying so. */
  private exportBlocked(): boolean {
    return this.failed.includes('list') || this.failed.includes('agents');
  }

  private exportDecisions(): void {
    downloadBlob(
      new Blob([decisionsCsv(this.decisions, this.asOf)], {
        type: 'text/csv',
      }),
      `compliance-decisions-${this.stamp()}.csv`
    );
  }

  private stamp(): string {
    return `${this.asOf.toISOString().slice(0, 19).replace(/:/g, '')}Z`;
  }

  /* ----------------------------- rendering ---------------------------- */

  private renderStrip() {
    const stat = (
      verdict: Verdict,
      label: string,
      sub: string,
      testId: string
    ) =>
      html`<button
        class="stat"
        type="button"
        aria-pressed=${this.tab === verdict ? 'true' : 'false'}
        data-testid=${testId}
        @click=${() => this.setTab(verdict)}
      >
        <span class="stat-label">${label}</span>
        <span class="stat-value">${this.tabCount(verdict) ?? '—'}</span>
        <span class="stat-sub">${sub}</span>
      </button>`;
    const agents = this.agents?.items ?? [];
    const notOnboarded = agents.reduce((n, a) => n + a.not_onboarded_count, 0);
    const e = this.enforcement;
    return html`<section class="strip" aria-label="Summary">
      ${stat(
        'needs_decision',
        'Unreviewed or unverified',
        'Includes changed content and missing evidence',
        'stat-needs'
      )}
      ${stat(
        'not_allowed',
        'Not allowed, still in use',
        'Marked not allowed and still reported',
        'stat-not-allowed'
      )}
      ${stat('approved', 'Approved', 'Allowed on this account', 'stat-approved')}
      <div class="stat" data-testid="stat-agents">
        <span class="stat-label">Agents not onboarded</span>
        <span class="stat-value">${notOnboarded}</span>
        <span class="stat-sub"
          >${agents.length} agent ${agents.length === 1 ? 'type' : 'types'}
          seen${
            this.fleet
              ? this.fleet.truncated
                ? ` · ${this.fleet.summary.devicesReporting} reporting among the first ${this.fleet.devicesShown} of ${this.fleet.devicesTotal} devices`
                : ` · ${this.fleet.summary.devicesReporting} devices reporting`
              : ''
          }</span
        >
      </div>
      ${e ? this.renderEnforcementStat(e) : nothing}
    </section>`;
  }

  /** One line per enforcement mechanism, so neither hides the other. */
  private renderEnforcementStat(e: EnforcementState) {
    const d = e.delivery;
    const runtime =
      e.runtimeDenial === null
        ? html`<span class="meta">not loaded</span>`
        : e.runtimeDenial
          ? html`<strong>On</strong>
              <span class="meta">· ${EXTENSION_BLOCKING_TEXT.runtimeOn}</span>`
          : html`<strong>Off</strong>`;
    const overlay = !d
      ? html`<span class="meta">not loaded</span>`
      : d.enabled
        ? html`<strong
              >${d.delivered_current} of ${d.governed_devices} devices</strong
            >
            <span class="meta">have the current managed settings</span>`
        : html`<strong>Off</strong>`;
    const recordedOnly =
      e.runtimeDenial === false &&
      d !== null &&
      extensionBlockingOff(e.runtimeDenial, d.enabled);
    return html`<div class="stat" data-testid="stat-enforcement">
      <span class="stat-label">Extension blocking (Claude Code)</span>
      <span class="stat-line" data-mechanism="runtime"
        >Runtime denial ${runtime}</span
      >
      <span class="stat-line" data-mechanism="overlay"
        >Managed overlay ${overlay}</span
      >
      ${
        recordedOnly
          ? html`<span class="stat-sub"
              >${EXTENSION_BLOCKING_TEXT.recordedOnly}</span
            >`
          : nothing
      }
    </div>`;
  }

  private renderToolbar(items: ComplianceItem[]) {
    const agents = agentOptions(
      [...[...this.seenAgents].map((agentKind) => ({ agentKind })), ...items],
      (this.agents?.items ?? []).map((a) => a.agent_kind),
      this.filters.agent
    );
    const select = (
      key: keyof ItemFilters,
      label: string,
      options: [string, string][]
    ) =>
      html`<sl-select
        size="small"
        clearable
        placeholder=${label}
        aria-label=${label}
        data-filter=${key}
        value=${this.filters[key] ?? ''}
        @sl-change=${(e: Event) =>
          this.setFilter(key, String((e.target as HTMLSelectElement).value))}
      >
        ${options.map(
          ([value, text]) => html`<sl-option value=${value}>${text}</sl-option>`
        )}
      </sl-select>`;
    return html`<div class="bar">
      <sl-input
        size="small"
        type="search"
        clearable
        placeholder="Search by name"
        aria-label="Search by name"
        data-testid="search"
        .value=${this.filters.q ?? ''}
        @sl-input=${(e: Event) =>
          this.setFilter('q', (e.target as HTMLInputElement).value)}
      ></sl-input>
      ${select('kind', 'All kinds', [
        ['agent', 'Agent types'],
        ...([
          'plugin',
          'skill',
          'mcp_server',
          'command',
          'subagent',
          'hook',
        ].map((k) => [k, `${extensionKindLabel(k)}s`]) as [string, string][]),
      ])}
      ${select('agent', 'All agents', agents)}
      ${pinControl('inventory', { inventory: '1', tab: TAB_IDS[this.tab], kind: this.filters.kind, agent: this.filters.agent, legacy: this.filters.legacy ? '1' : '', sort: this.sort })}
      ${
        this.counts?.legacy_any_version || this.filters.legacy
          ? html`<sl-checkbox
              size="small"
              data-testid="legacy-filter"
              .checked=${!!this.filters.legacy}
              @sl-change=${(e: Event) => {
                this.filters = {
                  ...this.filters,
                  legacy: (e.target as HTMLInputElement).checked || undefined,
                };
                this.saveList();
                void this.loadList();
              }}
              >Approved before pinning
              (${this.counts?.legacy_any_version ?? 0})</sl-checkbox
            >`
          : nothing
      }
      <sl-select
        size="small"
        aria-label="Sort"
        data-testid="sort"
        value=${this.sort}
        @sl-change=${(e: Event) =>
          this.setSort(
            String((e.target as HTMLSelectElement).value) as ItemSort
          )}
      >
        ${(Object.keys(SORT_LABELS) as ItemSort[]).map(
          (key) =>
            html`<sl-option value=${key}>Sort: ${SORT_LABELS[key]}</sl-option>`
        )}
      </sl-select>
      <span class="count" aria-live="polite" data-testid="row-count"
        >${items.length}
        ${items.length === 1 ? 'item' : 'items'}${
          this.hasMore() ? ' loaded' : ''
        }</span
      >
    </div>`;
  }

  private async selectAllMatching(): Promise<void> {
    const token = this.listToken;
    this.busy = 'select-all';
    try {
      while (this.hasMore() && token === this.listToken) {
        const previous = Object.values(this.slices).map(
          (slice) => slice.next_cursor
        );
        await this.loadMore();
        if (
          Object.values(this.slices).every(
            (slice, index) => slice.next_cursor === previous[index]
          )
        )
          return;
      }
      if (token === this.listToken)
        this.selected = new Set(this.items().map((item) => item.key));
    } finally {
      this.busy = '';
    }
  }

  private renderBulk(items: ComplianceItem[], loaded: ComplianceItem[]) {
    if (!this.canManage) return nothing;
    const chosen = loaded.filter((i) => this.selected.has(i.key));
    const all =
      items.length > 0 && items.every((i) => this.selected.has(i.key));
    return html`<div class="bulk" data-testid="bulk">
      <sl-checkbox
        size="small"
        ?checked=${all}
        ?indeterminate=${chosen.length > 0 && !all}
        ?disabled=${items.length === 0 || !!this.busy || this.listLoading}
        data-testid="select-all"
        @sl-change=${() =>
          (this.selected = all ? new Set() : new Set(items.map((i) => i.key)))}
        >Select all ${items.length} shown</sl-checkbox
      >
      ${
        all && (this.hasMore() || chosen.length < loaded.length)
          ? html`<sl-button
              size="small"
              variant="text"
              data-testid="select-all-matching"
              ?loading=${this.busy === 'select-all'}
              ?disabled=${!!this.busy || this.listLoading}
              @click=${() => void this.selectAllMatching()}
              >Select all matching items</sl-button
            >`
          : nothing
      }
      ${
        chosen.length
          ? html`${
              this.tab !== 'approved'
                ? html`<sl-button
                    size="small"
                    variant="primary"
                    outline
                    data-action="bulk-approve"
                    ?loading=${this.busy === 'bulk'}
                    ?disabled=${!!this.busy || this.listLoading}
                    @click=${() => this.decide(chosen, 'approve')}
                    >Approve ${chosen.length}</sl-button
                  >`
                : nothing
            }
            ${
              this.tab !== 'not_allowed'
                ? html`<sl-button
                    size="small"
                    data-action="bulk-disallow"
                    ?loading=${this.busy === 'bulk'}
                    ?disabled=${!!this.busy || this.listLoading}
                    @click=${() => this.decide(chosen, 'disallow')}
                    >Mark ${chosen.length} not allowed</sl-button
                  >`
                : nothing
            }`
          : nothing
      }
    </div>`;
  }

  private renderRowActions(item: ComplianceItem) {
    if (!this.canManage) return nothing;
    const label = `${item.name} (${item.context.split(' · ')[0]})`;
    return html`<span class="actions">
      ${
        item.verdict !== 'approved'
          ? html`<sl-button
              size="small"
              data-action="approve"
              aria-label=${`Approve ${label}`}
              ?disabled=${!!this.busy}
              @click=${() => this.decide([item], 'approve')}
              >Approve</sl-button
            >`
          : nothing
      }
      ${
        item.verdict !== 'not_allowed' ||
        (item.agent && item.agent.decision?.approval_state === 'approved')
          ? html`<sl-button
              size="small"
              data-action="disallow"
              aria-label=${`Mark ${label} not allowed`}
              ?disabled=${!!this.busy}
              @click=${() => this.decide([item], 'disallow')}
              >Not allowed</sl-button
            >`
          : nothing
      }
    </span>`;
  }

  private renderDrill(item: ComplianceItem) {
    if (item.agent) {
      const agent = item.agent as AgentTypeUse;
      return html`<table aria-label=${`Devices running ${item.name}`}>
          <thead>
            <tr>
              <th scope="col">Device</th>
              <th scope="col">Version</th>
              <th scope="col">Status</th>
              <th scope="col" class="hide-narrow">Last seen</th>
              <th scope="col"><span class="visually-hidden">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            ${agent.devices.map(
              (d) =>
                html`<tr data-device=${d.device}>
                  <td class="cell">${this.renderDeviceCell(d.device)}</td>
                  <td class="cell">${d.version ?? 'Not reported'}</td>
                  <td class="cell">
                    ${itemReasonLabel(d.reason)}${
                      d.onboarded ? '' : ' · Not onboarded'
                    }
                  </td>
                  <td class="cell hide-narrow">
                    ${relativeTime(d.last_seen_at ?? '', 'Unknown')}
                  </td>
                  <td class="cell">
                    ${
                      !d.onboarded && d.candidate_id
                        ? html`<span class="actions">
                            <sl-copy-button
                              value=${`preloop agents onboard ${agent.agent_kind}`}
                              copy-label="Copy onboard command"
                              data-action="onboard"
                            ></sl-copy-button>
                            ${
                              this.canManage
                                ? html`<sl-button
                                    size="small"
                                    data-action="ignore"
                                    ?disabled=${!!this.busy}
                                    @click=${() =>
                                      this.ignore(
                                        d.candidate_id as string,
                                        agent.agent_kind
                                      )}
                                    >Ignore</sl-button
                                  >`
                                : nothing
                            }
                          </span>`
                        : nothing
                    }
                  </td>
                </tr>`
            )}
          </tbody>
        </table>
        ${
          agent.devices_truncated
            ? html`<p class="meta">
                Showing the first ${agent.devices.length} devices.
              </p>`
            : nothing
        }
        ${
          this.agents && !this.agents.versions_visible
            ? html`<p class="meta">
                Runner-reported versions are visible to account admins only.
              </p>`
            : nothing
        }`;
    }
    const rows = this.devices[item.key];
    if (rows === 'loading' || rows === undefined)
      return html`<sl-spinner aria-label="Loading devices"></sl-spinner>`;
    return html`<table aria-label=${`Devices with ${item.name}`}>
      <thead>
        <tr>
          <th scope="col">Device</th>
          <th scope="col" class="hide-narrow">Owner</th>
          <th scope="col">Version</th>
          <th scope="col">Status</th>
          <th scope="col" class="hide-narrow">Scope</th>
          <th scope="col" class="hide-narrow">Last seen</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map(
          (d) =>
            html`<tr>
              <td class="cell">${this.renderDeviceCell(d.fingerprint)}</td>
              <td class="cell hide-narrow">
                ${this.renderOwners(d.fingerprint)}
              </td>
              <td class="cell">${d.version ?? 'Not reported'}</td>
              <td class="cell">
                ${itemReasonLabel(d.effective_state ?? d.approval_state)}
              </td>
              <td class="cell hide-narrow">${extensionScopeLabel(d.scope)}</td>
              <td class="cell hide-narrow">${relativeTime(d.last_seen_at)}</td>
            </tr>`
        )}
      </tbody>
    </table>`;
  }

  /** A device by name, linked to its page; runner-only keys stay short. */
  private renderDeviceCell(key: string) {
    const device = this.directory.devices.get(key);
    if (!device && !isFingerprint(key))
      return html`<span title=${key}>Runner ${key.slice(0, 8)}</span>`;
    const named =
      device ?? this.namedDevices({ deviceRefs: [key] } as ComplianceItem)[0];
    return html`<a href=${complianceHref(deviceHref(key))}
        >${deviceName(named)}</a
      >${
        device && deviceContext(device)
          ? html`<span class="sub">${deviceContext(device)}</span>`
          : nothing
      }`;
  }

  private renderOwners(key: string) {
    const people = this.directory.devices.get(key)?.people ?? [];
    if (!people.length) return html`<span class="meta">Unknown</span>`;
    return people.map(
      (p, i) =>
        html`${i ? ', ' : ''}<a href=${personHref(p.id)} title=${p.email ?? ''}
            >${p.name}</a
          >${p.claimed ? html` ${claimedBadge()}` : nothing}`
    );
  }

  private showMore(total: number): void {
    if (this.shown < total) this.shown += ROWS_SHOWN;
    else if (this.hasMore()) {
      this.shown += ROWS_SHOWN;
      void this.loadMore();
    }
  }

  /** Set each render: whether rows carry the Loaded column. */
  private loadedColumn = false;

  private renderInventory() {
    const all = this.items();
    this.loadedColumn = this.showLoaded(all);
    const items = all.slice(0, this.shown);
    const verdict = VERDICTS.find((v) => v.key === this.tab)!;
    const filtered = Object.values(this.filters).some(Boolean);
    return html`<section
      class="section content-card"
      id=${SECTION_IDS.outOfPolicy}
      aria-labelledby="inventory-title"
    >
      <div class="card-header-with-action">
        <h2 id="inventory-title">Extensions and agents in use</h2>
        <sl-button
          size="small"
          data-testid="export-csv"
          ?disabled=${all.length === 0 || !!this.busy || this.exportBlocked()}
          title=${
            this.exportBlocked()
              ? 'Part of this tab failed to load. Retry before exporting.'
              : ''
          }
          ?loading=${this.busy === 'export'}
          @click=${() => this.exportItems()}
          >Export CSV</sl-button
        >
      </div>
      <sl-tab-group
        @sl-tab-show=${(e: CustomEvent<{ name: string }>) =>
          this.setTab(e.detail.name as Verdict)}
      >
        ${VERDICTS.map(
          (v) =>
            html`<sl-tab
              slot="nav"
              panel=${v.key}
              ?active=${v.key === this.tab}
              data-tab=${v.key}
              >${v.label}
              <sl-badge pill variant="neutral"
                >${this.tabCount(v.key) ?? '—'}</sl-badge
              ></sl-tab
            >`
        )}
      </sl-tab-group>
      ${this.renderToolbar(all)} ${this.renderBulk(items, all)}
      ${
        this.failed.includes('directory')
          ? html`<sl-alert variant="warning" open data-testid="directory-error"
              >Device and person names could not be loaded, so devices show by
              their short id. Retry to load the names.</sl-alert
            >`
          : this.directoryTruncated
            ? html`<sl-alert
                variant="warning"
                open
                data-testid="directory-truncated"
                >This account has more devices than the console loads names for;
                older devices show by their short id.</sl-alert
              >`
            : nothing
      }
      ${
        this.failed.includes('list')
          ? html`<sl-alert variant="danger" open data-testid="list-error"
              >Extensions in this tab could not be loaded.
              <sl-button size="small" @click=${() => this.loadList()}
                >Retry</sl-button
              ></sl-alert
            >`
          : this.listLoading && items.length === 0
            ? html`<sl-spinner aria-label="Loading"></sl-spinner>`
            : items.length === 0
              ? html`<div class="empty-state" data-testid="empty">
                  ${filtered ? 'No items match these filters.' : verdict.empty}
                </div>`
              : html`<div class="table-scroll inventory-scroll">
                  <table
                    class="styled-table"
                    data-testid="inventory"
                    aria-label=${verdict.label}
                  >
                    <thead>
                      <tr>
                        ${
                          this.canManage
                            ? html`<th scope="col" class="select-cell">
                                <span class="visually-hidden">Select</span>
                              </th>`
                            : nothing
                        }
                        ${this.sortHeader('name', 'Name')}
                        ${this.sortHeader('agent', 'Agent')}
                        <th scope="col">Why it is here</th>
                        ${this.sortHeader('devices', 'Devices')}
                        ${this.sortHeader('people', 'People', 'hide-narrow')}
                        <th scope="col" class="hide-narrow hide-medium">
                          Versions
                        </th>
                        <th scope="col" class="hide-narrow">First seen</th>
                        ${
                          this.loadedColumn
                            ? html`<th
                                scope="col"
                                title="Seats whose Claude Code reported loading it, last 90 days"
                              >
                                Loaded
                              </th>`
                            : nothing
                        }
                        <th scope="col">
                          <span class="visually-hidden">Actions</span>
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      ${repeat(
                        items,
                        (item) => item.key,
                        (item) => this.renderRow(item)
                      )}
                    </tbody>
                  </table>
                </div>`
      }
      ${
        all.length > items.length || this.hasMore()
          ? html`<div class="more">
              <sl-button
                size="small"
                data-testid="load-more"
                ?loading=${this.listLoading}
                @click=${() => this.showMore(all.length)}
                >Show more (${items.length} of
                ${all.length}${this.hasMore() ? '+' : ''})</sl-button
              >
            </div>`
          : nothing
      }
      <p class="meta">
        Each extension is one row per agent it is installed for. Open a row to
        see the devices it is on. Sorting applies to the rows loaded.
      </p>
    </section>`;
  }

  private sortHeader(key: ItemSort, label: string, extra = '') {
    const active = this.sort === key;
    const ascending = key === 'name' || key === 'agent';
    return html`<th
      scope="col"
      class=${extra}
      aria-sort=${active ? (ascending ? 'ascending' : 'descending') : 'none'}
    >
      <button
        class="sort"
        type="button"
        data-sort=${key}
        @click=${() => this.setSort(key)}
      >
        ${label}<span aria-hidden="true"
          >${active ? (ascending ? ' ↑' : ' ↓') : ''}</span
        >
      </button>
    </th>`;
  }

  /** Devices of an item: named and linked, three inline, the rest on demand. */
  private namedDevices(item: ComplianceItem): DiscoveryDevice[] {
    return item.deviceRefs.map(
      (fp) =>
        this.directory.devices.get(fp) ?? {
          fingerprint: fp,
          name: null,
          name_source: null,
          label: null,
          hostname: null,
          os: null,
          os_version: null,
          os_user: null,
          hardware_model: null,
          serial_number: null,
          cli_version: null,
          reported_at: null,
          people: [],
          agents: [],
          extension_count: 0,
          first_seen_at: null,
          last_seen_at: null,
          runner_ids: [],
        }
    );
  }

  private namedPeople(item: ComplianceItem): DevicePerson[] {
    const ids = item.personIds.length
      ? item.personIds
      : this.namedDevices(item).flatMap((d) => d.people.map((p) => p.id));
    const seen = new Set<string>();
    const out: DevicePerson[] = [];
    for (const id of ids) {
      const person = this.directory.people.get(id);
      if (person && !seen.has(id)) {
        seen.add(id);
        out.push(person);
      }
    }
    return out;
  }

  /**
   * Names in a cell: three inline, then "N more". The first click opens the
   * rest of the names the row carries; past that sample (or with no names
   * at all), "N more" opens the row's device list, which has every device.
   */
  private renderNames<T>(
    item: ComplianceItem,
    cell: 'devices' | 'people',
    entries: T[],
    total: number,
    render: (entry: T) => unknown
  ) {
    const count = Math.max(total, entries.length);
    if (count === 0) return html`<span class="meta">None</span>`;
    const key = `${item.key}:${cell}`;
    const shown = this.namesOpen.has(key)
      ? entries
      : entries.slice(0, NAMES_INLINE);
    const hiddenNamed = entries.length - shown.length;
    const rest = count - shown.length;
    const noun =
      cell === 'devices'
        ? rest === 1
          ? 'device'
          : 'devices'
        : rest === 1
          ? 'person'
          : 'people';
    const more =
      rest <= 0
        ? nothing
        : html`<li>
            <button
              class="more-names"
              type="button"
              data-more=${hiddenNamed > 0 ? 'names' : 'devices'}
              aria-label=${`${rest} more ${noun} for ${item.name}`}
              @click=${() => {
                if (hiddenNamed > 0) {
                  this.namesOpen = new Set(this.namesOpen).add(key);
                } else if (this.expanded !== item.key) void this.toggle(item);
              }}
            >
              ${shown.length ? `${rest} more` : `${rest} ${noun}`}
            </button>
          </li>`;
    return html`<ul class="names" data-names=${cell}>
      ${shown.map((entry) => html`<li>${render(entry)}</li>`)}${more}
    </ul>`;
  }

  private renderDeviceNames(item: ComplianceItem) {
    return this.renderNames(
      item,
      'devices',
      this.namedDevices(item),
      item.devices,
      (d) =>
        isFingerprint(d.fingerprint)
          ? html`<a
              href=${complianceHref(deviceHref(d.fingerprint))}
              title=${[deviceName(d), deviceContext(d)]
                .filter(Boolean)
                .join(' · ')}
              >${deviceName(d)}</a
            >`
          : html`<span title=${d.fingerprint}
              >Runner ${d.fingerprint.slice(0, 8)}</span
            >`
    );
  }

  private renderPeopleNames(item: ComplianceItem) {
    return this.renderNames(
      item,
      'people',
      this.namedPeople(item),
      item.people ?? 0,
      (p) =>
        html`<a
            href=${personHref(p.id)}
            title=${[p.name, p.email].filter(Boolean).join(' · ')}
            >${p.name}</a
          >${p.claimed ? html` ${claimedBadge()}` : nothing}`
    );
  }

  /** The Loaded column exists once the account has telemetry evidence. */
  private showLoaded(items: ComplianceItem[]): boolean {
    return items.some((item) => !!item.loaded);
  }

  private renderRow(item: ComplianceItem) {
    const open = this.expanded === item.key;
    const drillId = `drill-${item.key.replace(/[^a-zA-Z0-9_-]/g, '_')}`;
    const loadedColumn = this.loadedColumn;
    const cols = (this.canManage ? 9 : 8) + (loadedColumn ? 1 : 0);
    const versions = item.versions.slice(0, 3).join(', ');
    return html`<tr
        data-item=${item.key}
        aria-selected=${this.selected.has(item.key) ? 'true' : 'false'}
      >
        ${
          this.canManage
            ? html`<td class="select-cell">
                <sl-checkbox
                  size="small"
                  aria-label=${`Select ${item.name}`}
                  ?checked=${this.selected.has(item.key)}
                  @sl-change=${() => {
                    const next = new Set(this.selected);
                    if (next.has(item.key)) next.delete(item.key);
                    else next.add(item.key);
                    this.selected = next;
                  }}
                ></sl-checkbox>
              </td>`
            : nothing
        }
        <td class="name-cell">
          <button
            class="toggle"
            type="button"
            aria-expanded=${open ? 'true' : 'false'}
            aria-controls=${drillId}
            aria-label=${`${open ? 'Hide' : 'Show'} devices for ${item.name}`}
            @click=${() => this.toggle(item)}
          >
            <span class="caret" aria-hidden="true">${open ? '▾' : '▸'}</span>
          </button>
          ${
            item.extension
              ? html`<a
                  class="item-link"
                  href=${complianceHref(
                    extensionHref({
                      agent_kind: item.agentKind,
                      extension_kind:
                        item.kind as ExtensionKey['extension_kind'],
                      extension_id: (item.extension as ExtensionAggregate)
                        .extension_id,
                    })
                  )}
                  >${item.name}</a
                >`
              : html`<span class="item-name">${item.name}</span>`
          }
          <span class="sub"
            >${item.type === 'agent' ? 'Agent type' : extensionKindLabel(item.kind)}</span
          >
        </td>
        <td class="nowrap" data-col="agent">${agentLabel(item.agentKind)}</td>
        <td>
          <sl-badge
            class="chip"
            pill
            variant=${
              item.verdict === 'approved'
                ? 'success'
                : item.verdict === 'not_allowed'
                  ? 'danger'
                  : item.reason === 'unknown' || item.reason === 'undecided'
                    ? 'neutral'
                    : 'warning'
            }
            >${itemReasonLabel(item.reason)}</sl-badge
          >
          ${
            item.reason === 'content_changed'
              ? (item.extension as ExtensionAggregate).content_hashes?.map(
                  (bucket) =>
                    bucket.content_hash
                      ? html`<span class="sub"
                          >${bucket.pinned ? 'Approved' : 'Unpinned'}
                          <code title=${bucket.content_hash}
                            >${shortHash(bucket.content_hash)}</code
                          >
                          · ${bucket.device_count}
                          device${bucket.device_count === 1 ? '' : 's'}</span
                        >`
                      : nothing
                )
              : nothing
          }
          ${
            item.reason === 'legacy_any_version' && this.canManage
              ? html`<sl-button
                  size="small"
                  class="pin-current"
                  ?disabled=${!!this.busy}
                  @click=${() => this.pinCurrent(item)}
                  >Pin current content</sl-button
                >`
              : nothing
          }
          ${
            item.agent && (item.agent as AgentTypeUse).decision
              ? html`<span class="sub"
                  >${describeAgentPolicy(
                    (item.agent as AgentTypeUse).decision
                  )}</span
                >`
              : nothing
          }
        </td>
        <td data-col="devices">
          ${
            item.evidenceOnly
              ? html`<span data-testid="seen-in-telemetry"
                    >Seen in telemetry</span
                  ><span class="sub">Reported by the seat’s Claude Code</span>`
              : this.renderDeviceNames(item)
          }
        </td>
        <td class="hide-narrow" data-col="people">
          ${this.renderPeopleNames(item)}
        </td>
        <td class="hide-narrow hide-medium" title=${item.versions.join(', ')}>
          ${versions || html`<span class="meta">Not reported</span>`}${
            item.versions.length > 3
              ? html` <span class="meta">+${item.versions.length - 3}</span>`
              : nothing
          }
        </td>
        <td class="nowrap hide-narrow">
          ${relativeTime(item.firstSeen ?? '', '—')}
        </td>
        ${loadedColumn ? html`<td data-col="loaded">${loadedCell(item.loaded)}</td>` : nothing}
        <td class="row-actions">${this.renderRowActions(item)}</td>
      </tr>
      ${disclose(
        open,
        () =>
          html`<tr class="drill" id=${drillId}>
            <td colspan=${cols}>${this.renderDrill(item)}</td>
          </tr>`
      )}`;
  }

  private renderAgentPolicy() {
    const agents = this.agents?.items ?? [];
    return html`<section
      class="section content-card policy"
      id="agent-types"
      aria-labelledby="agent-types-title"
    >
      <h2 id="agent-types-title">Agent types</h2>
      <p class="meta">
        Decide which agent types are approved, and optionally which versions.
        "Minimum version" refuses anything older. "Blocked versions" refuses
        exact versions or a series such as <code>2.1.*</code>. A missing version
        leaves the version check unverified. ${AGENT_POLICY_NOT_ENFORCED}
      </p>
      ${
        this.failed.includes('agents')
          ? html`<sl-alert variant="danger" open data-testid="agents-error"
              >Agent types could not be loaded, so they are missing from the
              counts and tabs above.
              <sl-button size="small" @click=${() => this.load()}
                >Retry</sl-button
              ></sl-alert
            >`
          : agents.length === 0
            ? html`<div class="empty-state" data-testid="no-agents">
                No agents reported yet. Agents appear here once
                ${reporterLabel()} reports them on a device.
              </div>`
            : html`<div class="table-scroll">
                <table class="styled-table" data-testid="agent-policy">
                  <thead>
                    <tr>
                      <th scope="col">Agent type</th>
                      <th scope="col" class="hide-narrow">Versions in use</th>
                      <th scope="col" class="num">Devices</th>
                      <th scope="col">Decision</th>
                      <th scope="col">Minimum version</th>
                      <th scope="col">Blocked versions</th>
                      <th scope="col">
                        <span class="visually-hidden">Save</span>
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    ${agents.map((agent) => this.renderPolicyRow(agent))}
                  </tbody>
                </table>
              </div>`
      }
    </section>`;
  }

  private renderPolicyRow(agent: AgentTypeUse) {
    const label = agentLabel(agent.agent_kind);
    const versions = agent.versions
      .map((v) => v.version)
      .filter(Boolean)
      .join(', ');
    if (!this.canManage)
      return html`<tr data-agent=${agent.agent_kind}>
        <td>${label}</td>
        <td class="hide-narrow">${versions || 'Not reported'}</td>
        <td class="num">${agent.device_count}</td>
        <td colspan="4">${describeAgentPolicy(agent.decision)}</td>
      </tr>`;
    if (
      isNewConsole() &&
      currentConsoleSession()?.enabled &&
      agent.devices.some((d) => d.source === 'discovery')
    )
      return html`<tr data-agent=${agent.agent_kind}>
        <td>${label}</td>
        <td class="hide-narrow">${versions || 'Not reported'}</td>
        <td class="num">${agent.device_count}</td>
        <td colspan="3">${describeAgentPolicy(agent.decision)}</td>
        <td>
          <a
            href=${'/console/agents?reviewType=' + encodeURIComponent(agent.agent_kind)}
            >Review agent type</a
          >
        </td>
      </tr>`;
    const draft = this.draftFor(agent);
    const dirty = !!this.drafts[agent.agent_kind];
    const approved = draft.approval_state === 'approved';
    return html`<tr data-agent=${agent.agent_kind}>
      <td>${label}</td>
      <td class="hide-narrow">
        ${versions || html`<span class="meta">Not reported</span>`}
      </td>
      <td class="num">${agent.device_count}</td>
      <td>
        <sl-select
          size="small"
          aria-label=${`Decision for ${label}`}
          data-field="state"
          value=${draft.approval_state}
          @sl-change=${(e: Event) =>
            this.editDraft(agent, {
              approval_state: (e.target as HTMLSelectElement)
                .value as AgentApprovalState,
            })}
        >
          <sl-option value="unknown">Undecided</sl-option>
          <sl-option value="approved">Approved</sl-option>
          <sl-option value="unapproved">Not allowed</sl-option>
        </sl-select>
      </td>
      <td>
        <sl-input
          size="small"
          aria-label=${`Minimum version for ${label}`}
          placeholder="Any"
          data-field="min"
          ?disabled=${!approved}
          .value=${draft.min_version ?? ''}
          @sl-input=${(e: Event) =>
            this.editDraft(agent, {
              min_version: (e.target as HTMLInputElement).value.trim() || null,
            })}
        ></sl-input>
      </td>
      <td>
        <sl-input
          size="small"
          aria-label=${`Blocked versions for ${label}`}
          placeholder="None"
          data-field="blocked"
          ?disabled=${!approved}
          .value=${draft.blocked_versions.join(', ')}
          @sl-change=${(e: Event) =>
            this.editDraft(agent, {
              blocked_versions: parseVersionList(
                (e.target as HTMLInputElement).value
              ),
            })}
        ></sl-input>
      </td>
      <td>
        <sl-button
          size="small"
          variant=${dirty ? 'primary' : 'default'}
          data-action="save-policy"
          ?disabled=${!dirty || !!this.busy}
          ?loading=${this.busy === `policy:${agent.agent_kind}`}
          @click=${() => this.saveAgentPolicy(agent)}
          >Save</sl-button
        >
      </td>
    </tr>`;
  }

  private renderDecisions() {
    return html`<section
      class="section content-card"
      aria-labelledby="recent"
      id="decisions"
    >
      <div class="card-header-with-action">
        <h2 id="recent">Decision history</h2>
        <sl-button
          size="small"
          data-testid="export-decisions"
          ?disabled=${
            this.decisions.length === 0 || this.failed.includes('decisions')
          }
          @click=${this.exportDecisions}
          >Export CSV</sl-button
        >
      </div>
      ${
        this.failed.includes('decisions')
          ? html`<sl-alert variant="danger" open data-testid="decisions-error"
              >The decision history could not be loaded.
              <sl-button size="small" @click=${() => this.load()}
                >Retry</sl-button
              ></sl-alert
            >`
          : this.decisions.length === 0
            ? html`<div class="empty-state" data-testid="no-decisions">
                No decisions recorded yet.
              </div>`
            : html`<div class="table-scroll">
                  <table class="styled-table" data-testid="decisions">
                    <thead>
                      <tr>
                        <th scope="col">When</th>
                        <th scope="col">Who</th>
                        <th scope="col">What</th>
                        <th scope="col">Decision</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${this.decisions.map(
                        (row) =>
                          html`<tr>
                            <td class="nowrap">${relativeTime(row.at)}</td>
                            <td>${row.who}</td>
                            <td>
                              ${row.subject}
                              <span class="sub">${row.context}</span>
                            </td>
                            <td>
                              ${row.change}
                              ${
                                row.note
                                  ? html`<span class="sub">${row.note}</span>`
                                  : nothing
                              }
                            </td>
                          </tr>`
                      )}
                    </tbody>
                  </table>
                </div>
                <p class="meta">
                  The 50 most recent decisions. Every decision is also in the
                  audit log.
                </p>`
      }
    </section>`;
  }

  render() {
    if (this.reports) return this.reports.render();
    return html`
      <view-header
        headerText="Compliance"
        description="What runs on your organization's devices, what you approved, and who decided."
        width="wide"
      ></view-header>
      <div class="column-layout wide">
        <div class="main-column">
          <p class="honesty" data-testid="honesty">
            ${reportedNotAttested(this.agents?.report_sources)}
          </p>
          ${
            this.loading
              ? html`<sl-spinner aria-label="Loading"></sl-spinner>`
              : this.error
                ? html`<sl-alert variant="danger" open data-testid="error"
                    >${this.error}
                    <sl-button size="small" @click=${() => this.load()}
                      >Retry</sl-button
                    ></sl-alert
                  >`
                : this.canView
                  ? this.nothingReported()
                    ? this.renderNothingReported()
                    : html`${this.renderStrip()} ${this.renderInventory()}
                      ${this.renderAgentPolicy()}`
                  : html`<div class="empty-state" data-testid="no-access">
                      You need permission to view agents to see what is in use.
                    </div>`
          }
          <compliance-policy-settings
            class="section"
            @settings-loaded=${this.onSettingsLoaded}
            @compliance-settings-changed=${() => this.load()}
          ></compliance-policy-settings>
          ${
            !this.loading &&
            !this.error &&
            this.canView &&
            !(this.nothingReported() && this.decisions.length === 0)
              ? this.renderDecisions()
              : nothing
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

interface ControlRow {
  id: string;
  result: string;
  eligible: number;
  reporting: number;
  observed: string | null;
  revision: number;
  reason?: string;
}
interface CheckInfo {
  id: string | null;
  rules: Record<string, number>;
  enabled: boolean;
  facts: {
    checked_at?: string;
    population: string;
    eligible: number;
    reporting: number;
    excluded: number;
  };
  history: { id: string; at: string }[];
  more: boolean;
}
const CHECKS = '/compliance-checks';
const controlName = (key: string): string =>
  key === 'Device reporting'
    ? key
    : key.replace(/_/g, ' ') + ' · Extension policy';

class ComplianceChecks extends ReportsPage<ControlRow, CheckInfo> {
  private control = '';
  private offset = 0;
  private check = '';
  private initialPage?: object;
  constructor(host: LitElement, session: ConsoleSession) {
    super(host, session, 'Compliance');
    const params = new URLSearchParams(location.search);
    this.control = params.get('control') ?? '';
    this.check = params.get('check') ?? '';
    if (this.can('view_agents') && this.can('view_policies'))
      void this.loadCheck();
  }
  private loadCheck(): Promise<void> {
    return this.read(
      CHECKS +
        '?offset=' +
        this.offset +
        (this.check ? '&check=' + encodeURIComponent(this.check) : ''),
      (data) => {
        if (data.id && this.filters.check !== data.id) {
          const { state } = readPinOptions('compliance');
          this.bind(CHECKS, {
            ...(state && { state: state.replace('_', ' ') }),
            check: data.id,
            ...(this.control ? { control: this.control } : {}),
          });
          this.initialPage = this.list?.pager;
        }
      }
    );
  }
  private run = (): void => {
    const data = this.data;
    if (!data) return;
    const choices = new Set(Object.keys(data.rules));
    const edit = () =>
      this.open({
        title: 'Run check',
        action: 'Review check',
        body: () =>
          html` <p>
              Check this account against its assigned controls. Missing evidence
              stays unknown.
            </p>
            ${Object.keys(data.rules).map(
              (key) =>
                html`<label>
                  <input
                    type="checkbox"
                    .checked=${choices.has(key)}
                    @change=${(e: Event) => ((e.target as HTMLInputElement).checked ? choices.add(key) : choices.delete(key))}
                  />
                  <span
                    ><strong>${controlName(key)}</strong
                    ><br />${key === 'Device reporting' ? 'A device report in the last seven days. The expected roster includes silent devices.' : 'A recent device report and a current policy delivery receipt.'}</span
                  >
                </label>`
            )}
            <p>
              Reports show observed activity. They do not attest to device
              state.
            </p>`,
        submit: () => {
          if (!choices.size) throw Error('Choose at least one check.');
          const rules = Object.fromEntries(
            [...choices].map((key) => [key, data.rules[key]])
          );
          this.open({
            title: 'Review check',
            action: 'Run check',
            body: () =>
              html` <p>
                  Check observed coverage in this account. Missing evidence
                  stays unknown.
                </p>
                ${Object.entries(rules).map(([key, v]) => html`<p>${controlName(key)} · Revision ${v}</p>`)}
                <button @click=${edit}>Edit checks</button>`,
            submit: async () => {
              const receipt = await recordRead<{
                id: string;
                eligible: number;
              }>(CHECKS, undefined, { rules });
              this.check = receipt.id;
              this.control = '';
              this.offset = 0;
              this.invalidate();
              await this.loadCheck();
              if (
                this.data?.id !== receipt.id ||
                receipt.eligible !== this.data.facts.eligible
              )
                throw Error('Could not verify yet. Check again.');
              history.replaceState(
                history.state,
                '',
                '/console/reports/compliance?check=' + receipt.id
              );
              return (
                'Check ' +
                receipt.id.slice(0, 8) +
                ' completed for ' +
                receipt.eligible +
                ' eligible devices.'
              );
            },
          });
        },
      });
    edit();
  };
  private download = (data: CheckInfo): void =>
    this.open({
      title: 'Export results',
      action: 'Export results',
      body: () =>
        html` <p>
          Save the ${day(data.facts.checked_at)} check for this account,
          including all controls, revisions and device coverage gaps, as JSON.
        </p>`,
      submit: async () => {
        const snapshot = await recordRead<{ id: string; eligible: number }>(
          CHECKS + '/' + data.id + '/export'
        );
        if (
          snapshot.id !== data.id ||
          snapshot.eligible !== data.facts.eligible
        )
          throw Error('Could not verify yet. Check again.');
        downloadBlob(
          new Blob([JSON.stringify(snapshot, null, 2)], {
            type: 'application/json',
          }),
          'compliance-' + data.id + '.json'
        );
        return (
          'Downloaded results for ' + snapshot.eligible + ' eligible devices.'
        );
      },
    });
  render(): unknown {
    const data = this.data,
      info = data?.facts;
    const allowed = this.can('view_agents') && this.can('view_policies');
    const main = '/console/reports/compliance';
    const base = data?.id
      ? { check: data.id, ...(this.control ? { control: this.control } : {}) }
      : {};
    // A check usually contains only a few controls. Keep the same slots
    // through the metadata and row reads instead of inserting a full page.
    const pending =
      !data ||
      Boolean(
        data.id &&
        !this.list?.pager?.ready &&
        !this.list?.pager?.pageFailed &&
        this.initialPage === this.list?.pager
      );
    const content = !allowed
      ? html`<p>
          An admin can grant access to agents and rules.
          <a href="/console">Go back</a>
        </p>`
      : pending || !data
        ? this.skeleton()
        : !data.id
          ? html`<p class="record-panel">
              Run a check to see which devices report their controls.
            </p>`
          : this.control
            ? html`<a href=${main + '?check=' + data.id}>All controls</a>
                ${this.table(
                  controlName(this.control),
                  ['Device', 'Result', 'Gap'],
                  (r) => ({
                    id: r.id,
                    name: r.id.slice(0, 12),
                    href: '/console/devices/' + encodeURIComponent(r.id),
                    facts: [badge('Unknown'), r.reason],
                    actions: html`<p>${day(r.observed)}</p>`,
                  }),
                  'No coverage gaps were recorded.',
                  nothing,
                  base
                )}`
            : this.table(
                'Controls',
                ['Control', 'Result', 'Coverage'],
                (r) => ({
                  id: r.id,
                  name: controlName(r.id),
                  href:
                    main +
                    '?check=' +
                    data.id +
                    '&control=' +
                    encodeURIComponent(r.id),
                  facts: [
                    badge(
                      r.result,
                      r.result === 'Passed'
                        ? 'success'
                        : r.result === 'Needs review'
                          ? 'warning'
                          : 'neutral'
                    ),
                    r.reporting + ' of ' + r.eligible,
                  ],
                  actions: html`<p>
                      Last observation · ${day(r.observed)} · Revision
                      ${r.revision}
                    </p>
                    <a href="/console/agents/extensions"
                      >Extension decisions</a
                    >`,
                }),
                'Run a check to see which devices report their controls.',
                html`${pinControl('compliance', { state: String(this.filters.state || '').replace(' ', '_'), control: this.control.replace(' ', '_'), check: this.check })}${selectField(
                  'Result',
                  String(this.filters.state ?? ''),
                  {
                    '': 'Any result',
                    Passed: 'Passed',
                    'Needs review': 'Needs review',
                    Unknown: 'Unknown',
                  },
                  (v) => this.filter('state', v)
                )}`,
                base
              );
    return this.shell(
      info?.checked_at
        ? 'Last checked ' +
            day(info.checked_at) +
            ' · ' +
            info.reporting +
            ' of ' +
            info.eligible +
            ' devices reported in the last seven days.'
        : 'Check observed devices and agents against required controls.',
      allowed ? this.primary('Run check', this.run, !data) : nothing,
      content,
      allowed && pending
        ? nothing
        : html`<h2>In this account</h2>
            ${data && !data.enabled ? html`<p>Inventory collection is off. Turn it on in <a href=${main + '?inventory=1'}>collection settings</a> to gather evidence.</p>` : nothing}
            ${
              info?.checked_at
                ? html`<p>
                      ${info.population} · ${info.excluded} outside the roster
                    </p>
                    <p>
                      Evidence as of
                      ${new Date(info.checked_at).toLocaleString()}
                    </p>`
                : nothing
            }
            <p>Missing evidence stays unknown.</p>
            ${this.can('view_agents') ? html`<a href="/console/agents/extensions">Agents and extensions</a><a href=${main + '?inventory=1#agent-types'}>Agent types: approved, blocked and versions</a><a href=${main + '?inventory=1#decisions'}>Decision history and its CSV</a><a href=${main + '?inventory=1'}>Inventory and policy settings</a>` : nothing}
            ${this.can('view_device_fleet') ? html`<a href="/console/devices">Devices</a>` : nothing}
            ${
              data?.id
                ? html`<details>
                    <summary>More</summary>
                    <button @click=${() => this.download(data)}>
                      Export results
                    </button>
                    <h2>History</h2>
                    ${data.history.map((row) => html`<a href=${main + '?check=' + row.id}>${new Date(row.at).toLocaleString()} · ${row.id.slice(0, 8)}</a>`)}
                    ${
                      this.offset
                        ? html`<button
                            @click=${() => {
                              this.offset -= 50;
                              void this.loadCheck();
                            }}
                          >
                            Newer checks
                          </button>`
                        : nothing
                    }
                    ${
                      data.more
                        ? html`<button
                            @click=${() => {
                              this.offset += 50;
                              void this.loadCheck();
                            }}
                          >
                            Older checks
                          </button>`
                        : nothing
                    }
                  </details>`
                : nothing
            }`
    );
  }
}
