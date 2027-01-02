import { disclose } from '../console-motion';
import { pinControl, readPinOptions } from './pin-view';
import { consoleHref } from '../console-route-aliases';
import { LitElement, css, html, nothing } from 'lit';
import type { PropertyValues, TemplateResult } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import './extension-enforcement';
import './extension-content';
import './inventory-risk-check';
import { readAdvice, skillOrigin } from '../utils/extension-read';
import { tableScrollStyles } from '../styles/table-scroll';
import { formatRelativeTime, parseUTCDate } from '../utils/date';
import { confirmDialog, showToast } from './confirm-dialog';
import { approveDialog } from './extension-approve-dialog';
import {
  changedContentConsequence,
  type ChangedContentMode,
} from '../compliance-settings';
import { loadExtensionMode } from '../extension-mode-api';
import { agentKindLabel } from '../utils/agent-kinds';
import { fleetHref, type FleetFinding } from '../device-fleet-api';
import { downloadText } from '../utils/records-format';
import {
  getExtensionEnforcementStatuses,
  type ExtensionEnforcementStatus,
} from '../extension-enforcement-api';
import {
  addExtensionPin,
  deleteExtensionPin,
  extensionAccess,
  fetchExtensionPolicyText,
  approvalModeLabel,
  getCurrentHashes,
  getExtensionPins,
  getExtensions,
  getExtensionDevices,
  setBulkExtensionApproval,
  setExtensionApproval,
  type ExtensionAggregate,
  type ExtensionLoaded,
  type ExtensionCoverage,
  type ExtensionApprovalState,
  type ExtensionEffectiveState,
  type ExtensionFilters,
  type ExtensionPin,
  type ExtensionKey,
  type ExtensionPage,
  type ExtensionSource,
  type InstalledExtension,
} from '../extension-inventory-api';
import {
  canManageExtensionContent,
  getExtensionContent,
  getExtensionContentSettings,
  updateExtensionContentSettings,
  type ExtensionContentSettings,
} from '../extension-content-api';
import {
  CAPABILITY_FILTER_LABELS,
  EXTENSION_KIND_LABELS,
  SOURCE_LABELS,
  bundleSummary,
  childrenOf,
  displayName,
  isPreloopHook,
  extensionPurpose,
  extensionSource,
  groupBundled,
} from './extension-decision';

// Exclusive lower bound: this release has no extension collector.
export const EXTENSION_COLLECTOR_VERSION_FLOOR = '1.0.2';

/** Unknown and development versions are not evidence that an upgrade is needed. */
/** Extension id the server stores when Claude Code withheld the name. */
const REDACTED_ID = 'redacted';

function isEvidenceOnly(row: InstalledExtension | ExtensionAggregate): boolean {
  return !('fingerprint' in row) && !!row.evidence_only;
}

/**
 * The Loaded cell (#2869): "2 seats, 3d ago", "Not in the last 90 days", or
 * nothing when the account sends no Claude Code telemetry.
 */
export function loadedCell(
  loaded: ExtensionLoaded | null | undefined,
  now: Date = new Date()
): TemplateResult | typeof nothing {
  if (!loaded) return nothing;
  if (!loaded.seats || !loaded.last_loaded_at)
    return html`<span class="meta">Not in the last 90 days</span>`;
  const seats = `${loaded.seats} ${loaded.seats === 1 ? 'seat' : 'seats'}`;
  return html`<span title=${loaded.last_loaded_at}
    >${seats}, ${formatRelativeTime(loaded.last_loaded_at, now)}</span
  >`;
}

export function collectorTooOld(version: string | null): boolean {
  const match =
    /^v?(\d+)\.(\d+)\.(\d+)(?:-[a-zA-Z][\w.-]*)?(?:\+[\w.-]+)?$/.exec(
      version || ''
    );
  if (!match) return false;
  const floor = EXTENSION_COLLECTOR_VERSION_FLOOR.split('.').map(Number);
  for (let i = 0; i < 3; i++) {
    const difference = Number(match[i + 1]) - floor[i];
    if (difference) return difference < 0;
  }
  return true;
}

/** Seven-day maximum runner interval plus one day of grace. */
export const EXTENSION_REPORT_STALE_MS = 8 * 24 * 60 * 60 * 1000;

export interface ReasonText {
  /** What happened, in plain words. */
  text: string;
  /** The one next step for this reason. */
  step: string;
  /** Command for the step, if any; rendered on its own line. */
  command?: string;
}

const LOCAL_CHECK = 'preloop agents discover --inventory';

/**
 * Collector failure codes, from cli/internal/cmd/agents_inventory_extensions.go.
 * Reports carry only the code, never the affected file, hook or project.
 */
export const EXTENSION_REASONS: Record<string, ReasonText> = {
  extension_hook_unbound: {
    text: 'A hooks folder holds a script that is not tied to an agent event, so it was not listed as a hook.',
    step: 'Register the script under an event in the agent settings, or remove it from the hooks folder.',
  },
  extension_unreadable: {
    text: 'Some extension files or folders could not be read, often because of file permissions.',
    step: 'Check which files fail locally, then fix their permissions.',
    command: 'preloop agents extensions --project .',
  },
  extension_malformed: {
    text: 'A settings, plugin or hooks file is not valid, or an entry has an unexpected shape, so it was skipped.',
    step: 'Find the file that fails locally and correct it.',
    command: 'preloop agents extensions --project .',
  },
  extension_project_unscanned: {
    text: 'A project has project-level extensions that this report did not scan.',
    step: 'From that project folder, report again with the project included.',
    command: 'preloop agents discover --report --project .',
  },
  extension_symlink: {
    text: 'An extension path is a symbolic link that leaves its extension directory, crosses to another disk, dangles or loops. Such links are not followed, so its contents were not listed.',
    step: 'Replace the link with the real folder if it should be inventoried.',
  },
  extension_unsafe_path: {
    text: 'A plugin points to an install path outside the home folder, so it was not read.',
    step: 'Reinstall the plugin in the default location if it should be inventoried.',
  },
  extension_file_limit: {
    text: 'An extension file is larger than the collector reads, so it was skipped.',
    step: 'Check for an unexpectedly large settings or plugin file.',
  },
  extension_limit: {
    text: 'The collector reached its limit on extensions, folder entries or projects. Some were not listed.',
    step: 'Remove unused extensions or projects, then report again.',
  },
  extension_unsupported_scope: {
    text: 'A Claude Code plugin is installed with a scope other than user, project or local, so it was not listed.',
    step: 'Update the Preloop CLI, then report again.',
    command: 'preloop update',
  },
  extension_unsupported_version: {
    text: 'The Claude Code plugin registry uses a format version this collector does not read, so its plugins were not listed.',
    step: 'Update the Preloop CLI, then report again.',
    command: 'preloop update',
  },
  // Codes for the whole report, sent when the collector itself failed.
  unavailable: {
    text: 'The collector could not finish checking this device, so some extensions may be missing.',
    step: 'Run the check on the device to see what did not answer, then report again.',
    command: LOCAL_CHECK,
  },
  permission_denied: {
    text: 'The collector was not allowed to read part of this device, so some extensions may be missing.',
    step: 'Run the check on the device to see what was refused, fix its permissions, then report again.',
    command: LOCAL_CHECK,
  },
  parse_failed: {
    text: 'The collector could not understand a file it read, so some extensions may be missing.',
    step: 'Run the check on the device to find the file, correct it, then report again.',
    command: LOCAL_CHECK,
  },
  timeout: {
    text: 'The collector ran out of time, so some extensions may be missing.',
    step: 'Report again. If it happens every time, run the check on the device to see what is slow.',
    command: LOCAL_CHECK,
  },
  unsupported: {
    text: 'The collector does not support this system or part of its setup, so some extensions may be missing.',
    step: 'Update the Preloop CLI, then report again.',
    command: 'preloop update',
  },
};

export const COLLECTOR_TOO_OLD: ReasonText = {
  text: `This collector does not collect extensions. Extension collection needs a Preloop CLI newer than ${EXTENSION_COLLECTOR_VERSION_FLOOR}.`,
  step: 'Update the Preloop CLI, then report again.',
  command: 'preloop update',
};

/** Problems with the files themselves. Settings-only kinds are not listed. */
const UNREAD_FILES = new Set([
  'outside_root',
  'other_device',
  'loop',
  'dangling',
  'too_large',
  'unreadable',
]);

/** Why the device could not read an extension, or nothing when it could. */
export function readProblem(
  row: InstalledExtension | ExtensionAggregate
): string {
  const status =
    'fingerprint' in row
      ? row.content_hash_status
      : row.content_hashes?.find((bucket) => bucket.status !== 'ok')?.status;
  return status && status !== 'ok' ? row.details?.read_problem || status : '';
}

export function reasonText(code: string): ReasonText {
  return (
    EXTENSION_REASONS[code] ?? {
      text: 'The collector reported a problem this page does not describe yet.',
      step: 'Contact support with the code below.',
    }
  );
}

/** Missing timestamps are unknown; healthy multi-day schedules stay current. */
export function reportStale(
  device: ExtensionCoverage,
  now = Date.now()
): boolean {
  // An omitted (older server) or null report time is unknown, not stale.
  if (!device.reported_at) return false;
  return (
    now - parseUTCDate(device.reported_at).getTime() > EXTENSION_REPORT_STALE_MS
  );
}

const sources: ExtensionSource[] = [
  'official_marketplace',
  'third_party_marketplace',
  'git',
  'local',
  'builtin',
  'unknown',
];
const states: ExtensionApprovalState[] = ['approved', 'unapproved', 'unknown'];
const filterStates: ExtensionEffectiveState[] = [
  ...states,
  'content_changed',
  'content_unverified',
];
/** Filter value for every state that needs a decision (a verdict, not a state). */
const NEEDS_DECISION = 'needs_decision';
const shortHash = (value: string): string => `${value.slice(0, 19)}…`;
const label = (value: string): string =>
  value.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
const keyOf = (row: ExtensionKey): string =>
  JSON.stringify([row.agent_kind, row.extension_kind, row.extension_id]);

const detailKey = (row: ExtensionKey): string =>
  JSON.stringify([
    keyOf(row),
    'fingerprint' in row ? (row as InstalledExtension).fingerprint : '',
    'profile_ref' in row ? (row as InstalledExtension).profile_ref : '',
    'scope' in row ? (row as InstalledExtension).scope : '',
    'project_ref_hash' in row
      ? (row as InstalledExtension).project_ref_hash
      : '',
  ]);

/** Presence and account-wide decisions; never implies loading or execution. */
@customElement('extension-inventory')
export class ExtensionInventory extends LitElement {
  @property() fingerprint = '';
  @property() hostname = '';
  @property({ attribute: false }) finding?: FleetFinding;
  @property({ attribute: false }) bulkUpdater = setBulkExtensionApproval;
  @property({ attribute: false }) confirmBulk = confirmDialog;
  @property({ attribute: false }) approveAsker = approveDialog;
  @property({ attribute: false }) modeLoader = loadExtensionMode;
  /** "Unapproved extensions", read once when a row or action needs it. */
  @state() private changedMode: ChangedContentMode | undefined = undefined;
  private modeRequest: Promise<ChangedContentMode> | null = null;
  @property({ attribute: false }) hashLoader = getCurrentHashes;
  @state() private selected = new Set<string>();
  @state() private showFullInventory = false;
  private focusedFinding = '';
  /** Limit rows to one agent kind, for example claude_code. */
  @property() agentKind = '';
  /**
   * Filter to open with: an effective state, or `needs_decision` for every
   * state that needs one, or `not_allowed`. Read once, on the first load.
   */
  @property() initialFilter = '';
  /** Replaces the default empty-state sentence when set. */
  @property() emptyText = '';
  @property({ attribute: false }) loader = getExtensions;
  @property({ attribute: false }) updater = setExtensionApproval;
  @property({ attribute: false }) accessLoader = extensionAccess;
  @property({ attribute: false }) policyLoader = fetchExtensionPolicyText;
  @property({ attribute: false }) policySaver = downloadText;
  @property({ attribute: false }) deviceLoader = getExtensionDevices;
  @property({ attribute: false }) pinLoader = getExtensionPins;
  @property({ attribute: false }) pinAdder = addExtensionPin;
  @property({ attribute: false }) pinRemover = deleteExtensionPin;
  @property({ attribute: false }) confirmUnpin = (message: string): boolean =>
    window.confirm(message);
  @property({ attribute: false }) copier = (text: string): Promise<void> =>
    navigator.clipboard.writeText(text);
  @property({ attribute: false }) contentSettingsLoader =
    getExtensionContentSettings;
  @property({ attribute: false }) contentSettingsSaver =
    updateExtensionContentSettings;
  @property({ attribute: false }) contentAccessLoader =
    canManageExtensionContent;
  @property({ attribute: false }) contentLoader = getExtensionContent;
  @property({ attribute: false }) statusLoader =
    getExtensionEnforcementStatuses;
  @state() private enforcementStatus = new Map<
    string,
    ExtensionEnforcementStatus
  >();
  @state() private expanded = '';
  /** The content hash being read in the expanded row. Set by a click. */
  @state() private reading = '';
  @state() private contentNotice: ExtensionContentSettings | null = null;
  /** Row whose approval this user just set to Unapproved. */
  @state() private unapprovedHint = '';
  @state() private copied = '';
  private expandedRow: InstalledExtension | ExtensionAggregate | null = null;
  @state() private pins: ExtensionPin[] = [];
  @state() private page: ExtensionPage | null = null;
  @state() private loading = true;
  @state() private canView = false;
  @state() private canManage = false;
  @state() private approvalRevision = 0;
  @state() private error = '';
  @state() private busy = '';
  @state() private downloading = false;
  @state() private stateFilter = '';
  @state() private sourceFilter = '';
  @state() private capabilityFilter = '';
  /** Plugins whose bundled skills are shown beneath them. */
  @state() private openBundles = new Set<string>();
  @state() private search = '';
  @state() private detailDevices: InstalledExtension[] = [];
  @state() private deviceCursor: string | null = null;
  @state() private deviceError = '';
  private searchTimer?: ReturnType<typeof setTimeout>;
  private requestId = 0;
  private access?: Promise<{ view: boolean; manage: boolean }>;

  static styles = [
    tableScrollStyles,
    css`
      :host {
        display: block;
        font-size: var(--console-text-body);
      }
      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        padding: 0;
        margin: -1px;
        overflow: hidden;
        clip: rect(0, 0, 0, 0);
        white-space: nowrap;
        border: 0;
      }
      .description {
        margin: 5px 0;
        font-weight: 400;
        max-width: 48ch;
        white-space: normal;
      }
      .invocation {
        display: block;
        font-size: var(--console-text-meta);
        margin-top: 4px;
        white-space: normal;
      }
      .bulk {
        display: flex;
        flex-wrap: wrap;
        gap: 8px 16px;
        align-items: center;
        margin: 0 0 12px;
      }
      .bulk label {
        cursor: pointer;
      }
      .selection {
        width: 1%;
      }
      .finding-context,
      .review-row {
        scroll-margin-top: 72px;
      }
      td[data-label='Approval'] {
        width: 12rem;
      }
      td[data-label='Approval'] sl-select {
        width: 100%;
      }
      .search {
        display: grid;
        gap: 5px;
        font-size: var(--console-text-meta);
      }
      .search input {
        font: inherit;
        color: inherit;
        background: var(--sl-input-background-color);
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        padding: 8px;
        min-width: 240px;
      }
      .extension-details td {
        white-space: normal;
        background: var(--console-surface);
      }
      .extension-details code {
        overflow-wrap: anywhere;
      }
      .extension-details p {
        margin: 8px 0;
      }
      .extension-details ul {
        padding-left: 20px;
      }
      .filters[hidden] {
        display: none;
      }
      .filters {
        display: flex;
        flex-wrap: wrap;
        gap: 16px;
        margin-bottom: 16px;
        align-items: end;
      }
      sl-select {
        min-width: 150px;
      }
      .meta,
      .empty {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .empty {
        min-height: 72px;
        display: grid;
        place-items: center;
      }
      table {
        width: 100%;
        border-collapse: collapse;
      }
      th,
      td {
        padding: 8px;
        text-align: left;
        border-bottom: 1px solid var(--console-hairline);
        vertical-align: top;
      }
      th {
        font-weight: 600;
      }
      .identity {
        overflow-wrap: anywhere;
        min-width: 220px;
        max-width: 44ch;
      }
      .kind-line {
        margin-top: 2px;
      }
      .source .meta {
        overflow-wrap: anywhere;
      }
      .caps {
        list-style: none;
        margin: 0;
        padding: 0;
        display: grid;
        gap: 2px;
        min-width: 160px;
      }
      .cap {
        font-size: var(--console-text-meta);
      }
      .cap.unknown {
        color: var(--console-meta-color);
      }
      .bundled-row td.identity {
        padding-left: 28px;
      }
      .bundle-toggle::part(base) {
        padding: 0;
        height: auto;
        line-height: 1.4;
      }
      .facts {
        display: grid;
        grid-template-columns: max-content 1fr;
        gap: 4px 16px;
        margin: 8px 0;
      }
      .facts dt {
        color: var(--console-meta-color);
      }
      .facts dd {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .number {
        text-align: right;
        font-variant-numeric: tabular-nums;
      }
      .meta {
        display: block;
      }
      code {
        font-size: var(--console-text-meta);
      }
      sl-badge {
        margin-left: 4px;
      }
      .hashes ul {
        list-style: none;
        margin: 0;
        padding: 0;
        display: grid;
        gap: 8px;
      }
      .hashes li {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        align-items: center;
      }
      .content-notice {
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-large);
        padding: 12px;
        margin-bottom: 16px;
        max-width: 960px;
      }
      .content-notice p {
        margin: 0 0 8px;
      }
      .content-notice-actions {
        display: flex;
        flex-wrap: wrap;
        gap: 16px;
        align-items: center;
      }
      .content-notice a {
        color: var(--console-link-color);
      }
      .content-reader {
        margin: 4px 0;
      }
      .summary {
        display: flex;
        flex-wrap: wrap;
        gap: 8px 16px;
        align-items: flex-start;
        margin-bottom: 16px;
      }
      .summary-text {
        padding-top: 2px;
      }
      details > summary {
        cursor: pointer;
        list-style-position: inside;
      }
      .coverage {
        flex: 1 1 320px;
      }
      .coverage-body {
        margin-top: 8px;
        padding: 12px;
        border: 1px solid var(--console-hairline);
        border-radius: 6px;
        max-width: 720px;
      }
      .coverage-body p,
      .steps p {
        margin: 0 0 8px;
      }
      .device + .device {
        border-top: 1px solid var(--console-hairline);
        padding-top: 8px;
      }
      .device h4 {
        margin: 0 0 4px;
        font-size: var(--console-text-body);
      }
      .meta.inline {
        display: inline;
      }
      .reasons {
        list-style: none;
        padding: 0;
        margin: 0 0 8px;
        display: grid;
        gap: 12px;
      }
      .reason p {
        margin: 0 0 4px;
      }
      .reason .code {
        color: var(--console-meta-color);
      }
      .command {
        display: flex;
        align-items: center;
        gap: 4px;
        margin: 0 0 8px;
        overflow-x: auto;
      }
      .command code {
        padding: 2px 6px;
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        white-space: pre;
      }
      .how {
        display: inline-block;
        font-weight: 400;
      }
      .how summary {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .how ul {
        margin: 4px 0 0;
        padding-left: 16px;
        max-width: 320px;
        font-size: var(--console-text-meta);
      }
      .skeleton {
        display: grid;
        gap: 12px;
        padding: 8px 0;
      }
      .skeleton sl-skeleton {
        height: 20px;
      }
      .empty-state {
        padding: 16px 0;
      }
      .footer {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-top: 16px;
      }
      .how-narrow {
        display: none;
      }
      .how-always {
        flex-basis: 100%;
      }
      @media (max-width: 640px) {
        .how-narrow {
          display: block;
          flex-basis: 100%;
        }
        thead {
          display: none;
        }
        table,
        tbody,
        tr,
        td {
          display: block;
        }
        td {
          border: 0;
          padding: 4px 0;
        }
        tr {
          padding: 12px 0;
          border-bottom: 1px solid var(--console-hairline);
        }
        td[data-label]::before {
          content: attr(data-label) ': ';
          color: var(--console-meta-color);
        }
        .number {
          text-align: left;
        }
      }
    `,
  ];

  protected willUpdate(changes: PropertyValues): void {
    if (
      !this.hasUpdated &&
      !this.fingerprint &&
      !this.agentKind &&
      !this.finding
    ) {
      const o = readPinOptions('extensions');
      this.stateFilter =
        o.state === 'waiting' ? 'needs_decision' : o.state || '';
      this.sourceFilter = o.source_kind || '';
      this.capabilityFilter = o.capability || '';
    }
    if (changes.has('initialFilter') && this.initialFilter) {
      const value =
        this.initialFilter === 'not_allowed'
          ? 'unapproved'
          : this.initialFilter;
      if (value === NEEDS_DECISION || filterStates.includes(value as never))
        this.stateFilter = value;
    }
  }

  protected updated(changes: PropertyValues): void {
    for (const key of [
      'fingerprint',
      'agentKind',
      'finding',
      'initialFilter',
    ] as const)
      if (changes.has(key)) {
        this.showFullInventory = false;
        this.focusedFinding = '';
        this.expandedRow = null;
        this.expanded = '';
        void this.refresh();
        return;
      }
  }
  disconnectedCallback(): void {
    this.requestId++;
    super.disconnectedCallback();
  }

  async refresh(append = false): Promise<void> {
    const id = ++this.requestId;
    this.loading = true;
    if (!append) this.selected = new Set();
    this.error = '';
    // Keep the current rows on screen while a refresh loads; the skeleton is
    // only for a panel that has nothing to show yet.
    try {
      // Permissions do not change while the panel is open: read them once.
      this.access ??= this.accessLoader();
      const access = await this.access;
      if (id !== this.requestId) return;
      this.canView = access.view;
      this.canManage = access.manage;
      if (!access.view) return;
      // The account-wide list carries the one-time notice; a single device's
      // or agent's panel does not repeat it.
      if (!append && !this.fingerprint && !this.agentKind)
        void this.loadContentNotice();
      const filters: ExtensionFilters = {
        q: this.search || undefined,
        fingerprint: this.fingerprint || undefined,
        agent_kind: this.agentKind || undefined,
        state: (this.stateFilter && this.stateFilter !== NEEDS_DECISION
          ? this.stateFilter
          : undefined) as ExtensionEffectiveState | undefined,
        verdict:
          this.stateFilter === NEEDS_DECISION ? NEEDS_DECISION : undefined,
        source_kind: (this.sourceFilter || undefined) as
          ExtensionSource | undefined,
        capability: (this.capabilityFilter ||
          undefined) as ExtensionFilters['capability'],
        cursor: append ? (this.page?.next_cursor ?? undefined) : undefined,
      };
      const finding = this.showFullInventory ? undefined : this.finding;
      const previouslyExpanded = this.expandedRow;
      const page = finding
        ? await this.findInstallation(finding, id)
        : await this.loader(filters);
      if (id !== this.requestId) return;
      this.page =
        append && this.page
          ? { ...page, items: [...this.page.items, ...page.items] }
          : page;
      if (finding && this.focusedFinding !== finding.id) {
        this.focusedFinding = finding.id;
        const match = page.items[0];
        if (match) void this.toggle(match);
        await this.updateComplete;
        if (id !== this.requestId) return;
        this.renderRoot
          .querySelector(match ? '.review-row' : '.finding-context')
          ?.scrollIntoView({ block: 'start' });
      }
      void this.refreshEnforcementStatus();
      if (
        this.page.items.some(
          (row) =>
            (row as ExtensionAggregate).effective_state === 'content_changed'
        )
      )
        void this.loadMode();
      this.dispatchEvent(
        new CustomEvent('extensions-loaded', {
          detail: {
            count: this.page.items.length,
            more: !!this.page.next_cursor,
          },
          bubbles: true,
          composed: true,
        })
      );
      // An open hash list re-reads its pins so pin and unpin show at once.
      if (
        this.expandedRow &&
        this.expandedRow === previouslyExpanded &&
        !append
      ) {
        const pins = await this.pinLoader(this.expandedRow);
        if (id === this.requestId) {
          this.pins = pins;
          if (
            !this.page.items.some((row) => detailKey(row) === this.expanded)
          ) {
            this.expanded = '';
            this.expandedRow = null;
          } else if (this.expandedRow && !('fingerprint' in this.expandedRow)) {
            void this.loadDetailDevices(this.expandedRow);
          }
        }
      }
    } catch (error) {
      this.access = undefined;
      if (id === this.requestId)
        this.error =
          error instanceof Error ? error.message : 'Could not load extensions';
    } finally {
      if (id === this.requestId) this.loading = false;
    }
  }

  private async findInstallation(
    finding: FleetFinding,
    requestId: number
  ): Promise<ExtensionPage> {
    const target = finding.evidence;
    const filters: ExtensionFilters = {
      fingerprint: this.fingerprint,
      agent_kind: String(target.agent_kind),
      extension_kind: target.kind as ExtensionKey['extension_kind'],
      extension_id: String(target.extension_id),
    };
    for (;;) {
      const page = await this.loader(filters);
      const match = page.items.find(
        (row) =>
          'fingerprint' in row &&
          (!target.profile_ref || row.profile_ref === target.profile_ref) &&
          (!target.scope || row.scope === target.scope) &&
          (target.project_ref_hash ?? null) === row.project_ref_hash
      );
      if (match || !page.next_cursor || this.requestId !== requestId)
        return { ...page, items: match ? [match] : [], next_cursor: null };
      filters.cursor = page.next_cursor;
    }
  }

  private async approve(row: ExtensionKey, event: Event): Promise<void> {
    const select = event.currentTarget as HTMLElement & {
      value: ExtensionApprovalState;
    };
    const next = select.value;
    // Keep the saved decision visible until the server accepts the change.
    select.value = row.approval_state;
    if (!this.canManage || this.busy || next === row.approval_state) return;
    this.busy = keyOf(row);
    this.error = '';
    try {
      if (next === 'approved') {
        if (!(await this.approveWithDialog(row))) return;
      } else await this.updater(row, next);
      this.unapprovedHint = next === 'unapproved' ? keyOf(row) : '';
      this.approvalRevision += 1;
      // Any decision can change the rendered settings and so every status.
      this.enforcementStatus = new Map();
      // Decisions are account-wide; refresh every visible occurrence and filter.
      await this.refresh();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save approval';
    } finally {
      this.busy = '';
    }
  }

  /** Hashes Approve pins now: the row's buckets when known, else the server. */
  private async currentHashes(row: ExtensionKey): Promise<string[]> {
    const buckets = (row as ExtensionAggregate).content_hashes;
    if (buckets && !this.fingerprint)
      return buckets
        .map((bucket) => bucket.content_hash)
        .filter((hash): hash is string => !!hash);
    return this.hashLoader(row);
  }

  /** Ask how to approve and save it; false when cancelled. */
  private async approveWithDialog(
    row: ExtensionKey,
    pinOnly = false
  ): Promise<boolean> {
    const choice = await this.approveAsker({
      name: row.details?.name || row.extension_id,
      kind: row.extension_kind,
      extension: row,
      hashes: await this.currentHashes(row),
      hasPins:
        row.approval_state === 'approved' &&
        (((row as ExtensionAggregate).pin_count ?? 0) > 0 ||
          row.approval_mode === 'pinned'),
      pinOnly,
      title: pinOnly ? `Pin current content of ${row.extension_id}` : undefined,
    });
    if (!choice) return false;
    await this.updater(row, 'approved', undefined, {
      contentScope: choice.scope,
      ...(choice.scope === 'any' ? { note: choice.note } : {}),
      keepExistingPins: choice.keepExistingPins,
    });
    return true;
  }

  /** "Pin current content" for an approval from before pinning. */
  private async pinCurrent(row: ExtensionKey): Promise<void> {
    if (!this.canManage || this.busy) return;
    this.busy = keyOf(row);
    this.error = '';
    try {
      if (!(await this.approveWithDialog(row, true))) return;
      this.approvalRevision += 1;
      await this.refresh();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not pin content';
    } finally {
      this.busy = '';
    }
  }

  private get selectable(): boolean {
    return this.canManage && !this.fingerprint;
  }

  private toggleSelection(row: ExtensionKey): void {
    const next = new Set(this.selected);
    const key = keyOf(row);
    if (!next.delete(key)) next.add(key);
    this.selected = next;
  }

  /** The account's mode, read once and shared by badges and bulk approve. */
  private loadMode(): Promise<ChangedContentMode> {
    this.modeRequest ??= this.modeLoader()
      .catch(() => null)
      .then((mode) => (this.changedMode = mode));
    return this.modeRequest;
  }

  private async decideSelected(
    state: 'approved' | 'unapproved'
  ): Promise<void> {
    if (!this.selectable || this.loading || this.busy) return;
    const rows =
      this.page?.items.filter((row) => this.selected.has(keyOf(row))) ?? [];
    if (!rows.length) return;
    const action =
      state === 'approved' ? 'Approve selected' : 'Mark unapproved';
    const count = `${rows.length} ${rows.length === 1 ? 'extension' : 'extensions'}`;
    this.busy = 'bulk';
    try {
      const mode = state === 'approved' ? await this.loadMode() : null;
      if (
        !(await this.confirmBulk({
          title: action,
          message: `Mark ${count} ${state} across the account?`,
          detail:
            state === 'approved'
              ? [
                  `Each extension is pinned to the content its devices report now. ${changedContentConsequence(
                    mode,
                    rows.map((row) => row.extension_kind)
                  )} Version constraints are kept.`,
                  ...rows.map((row) => {
                    const hashes = (
                      (row as ExtensionAggregate).content_hashes ?? []
                    ).filter((bucket) => bucket.content_hash).length;
                    return `${row.details?.name || row.extension_id}: ${hashes} ${hashes === 1 ? 'version' : 'versions'} pinned`;
                  }),
                ].join('\n')
              : 'Existing pins and version constraints are kept.',
          confirmLabel: action,
        }))
      )
        return;
      await this.bulkUpdater(rows, state);
      this.approvalRevision++;
      showToast(`${count} marked ${state}.`, 'success');
      await this.refresh();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save approvals';
    } finally {
      this.busy = '';
    }
  }

  private async selectAllMatching(): Promise<void> {
    this.busy = 'select-all';
    try {
      while (this.page?.next_cursor) {
        const previous = this.page.next_cursor;
        const request = this.requestId + 1;
        await this.refresh(true);
        if (this.requestId !== request || this.page?.next_cursor === previous)
          return;
      }
      this.selected = new Set(this.page?.items.map(keyOf) ?? []);
    } finally {
      this.busy = '';
    }
  }

  private bulkActions(): TemplateResult | typeof nothing {
    if (!this.selectable || !this.page?.items.length) return nothing;
    const rows = this.page.items;
    const count = this.selected.size;
    const disabled = !!this.busy || this.loading;
    return html`<div class="bulk">
      <label
        ><input
          type="checkbox"
          .checked=${count === rows.length}
          .indeterminate=${count > 0 && count < rows.length}
          ?disabled=${disabled}
          @change=${(event: Event) => {
            this.selected = new Set(
              (event.target as HTMLInputElement).checked ? rows.map(keyOf) : []
            );
          }}
        />
        Select all ${rows.length} shown</label
      >
      ${
        count === rows.length && this.page.next_cursor
          ? html`<sl-button
              size="small"
              variant="text"
              ?disabled=${disabled}
              @click=${() => void this.selectAllMatching()}
              >Select all matching extensions</sl-button
            >`
          : nothing
      }
      ${
        count
          ? html`<span aria-live="polite">${count} selected</span>
              <sl-button
                size="small"
                variant="primary"
                ?disabled=${disabled}
                @click=${() => this.decideSelected('approved')}
                >Approve selected</sl-button
              >
              <sl-button
                size="small"
                ?disabled=${disabled}
                @click=${() => this.decideSelected('unapproved')}
                >Mark unapproved</sl-button
              > `
          : nothing
      }
    </div>`;
  }

  private async downloadPolicy(): Promise<void> {
    if (this.downloading || !this.canView) return;
    this.downloading = true;
    this.error = '';
    try {
      const text = await this.policyLoader();
      this.policySaver('preloop-extension-policy.json', text);
    } catch (error) {
      this.error =
        error instanceof Error
          ? error.message
          : 'Could not download policy file';
    } finally {
      this.downloading = false;
    }
  }

  /** Run one account-wide write, then refresh every visible occurrence. */
  private async act(
    row: ExtensionKey,
    work: () => Promise<unknown>
  ): Promise<void> {
    if (!this.canManage || this.busy) return;
    this.busy = keyOf(row);
    this.error = '';
    try {
      await work();
      await this.refresh();
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save approval';
    } finally {
      this.busy = '';
    }
  }

  private async toggle(
    row: InstalledExtension | ExtensionAggregate
  ): Promise<void> {
    const key = detailKey(row);
    this.reading = '';
    if (this.expanded === key) {
      this.expanded = '';
      this.expandedRow = null;
      return;
    }
    this.expanded = key;
    this.expandedRow = row;
    this.pins = [];
    this.detailDevices = [];
    this.deviceCursor = null;
    this.deviceError = '';
    if (!('fingerprint' in row)) void this.loadDetailDevices(row);
    try {
      const pins = await this.pinLoader(row);
      if (this.expanded === key) this.pins = pins;
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not load pins';
    }
  }

  private unpin(row: ExtensionAggregate, pin: ExtensionPin): void {
    const last = this.pins.length === 1;
    const message = last
      ? 'Unpin the last content hash? An approval made with Approve stays tied to reviewed content, so every version devices report will read Changed since approval until someone approves it again. An approval made before pinning existed approves any content again instead.'
      : 'Unpin this content hash? Devices reporting it will show Changed since approval.';
    if (!this.confirmUnpin(message)) return;
    void this.act(row, () => this.pinRemover(row, pin.id));
  }

  /** Badges for states a name-only select cannot express. */
  private stateBadges(
    state: ExtensionEffectiveState | undefined,
    pinCount = 0,
    row?: ExtensionKey
  ): TemplateResult {
    const mode = row?.approval_state === 'approved' ? row.approval_mode : null;
    return html`${
      mode === 'any_version' || mode === 'legacy_any_version'
        ? html`<sl-badge variant="neutral" pill class="approval-mode ${mode}"
            >${approvalModeLabel(mode)}</sl-badge
          >`
        : nothing
    }${
      mode === 'legacy_any_version' && this.canManage && row
        ? html`<sl-button
            size="small"
            class="pin-current"
            ?disabled=${!!this.busy}
            @click=${() => this.pinCurrent(row)}
            >Pin current content</sl-button
          >`
        : nothing
    }${
      pinCount
        ? html`<sl-badge variant="neutral" pill class="pinned"
            >Pinned (${pinCount})</sl-badge
          >`
        : nothing
    }${
      state === 'content_changed'
        ? html`<sl-tooltip
            class="content-changed-tip"
            content=${changedContentConsequence(
              this.changedMode ?? null,
              row ? [row.extension_kind] : []
            )}
            ><sl-badge
              variant="warning"
              pill
              class="content-changed"
              tabindex="0"
              >Changed since approval</sl-badge
            ></sl-tooltip
          >`
        : state === 'content_unverified'
          ? html`<sl-badge variant="neutral" pill class="content-unverified"
              >Content unverified</sl-badge
            >`
          : nothing
    }`;
  }

  private hashList(row: ExtensionAggregate): TemplateResult {
    const pinned = new Map(this.pins.map((pin) => [pin.content_hash, pin]));
    // An any-version approval holds no pins: Approve this content instead.
    const canPin =
      this.canManage &&
      row.approval_state === 'approved' &&
      row.approval_mode !== 'any_version';
    return html`<tr class="hashes">
      <td colspan=${this.columnCount()}>
        <ul aria-label=${`Content hashes for ${row.extension_id}`}>
          ${(row.content_hashes ?? []).map((bucket) => {
            const pin = bucket.content_hash
              ? pinned.get(bucket.content_hash)
              : undefined;
            return html`<li>
              ${
                bucket.content_hash
                  ? html`<code title=${bucket.content_hash}
                      >${shortHash(bucket.content_hash)}</code
                    >`
                  : html`<span>No hash (${label(bucket.status)})</span>`
              }
              <span class="meta">${bucket.device_count} device profiles</span>
              ${
                pin
                  ? html`<span class="meta"
                      >Pinned by ${pin.pinned_by ?? 'a removed user'}
                      ${formatRelativeTime(pin.pinned_at)}</span
                    >`
                  : nothing
              }
              ${
                this.canManage && pin
                  ? html`<sl-button
                      size="small"
                      class="unpin"
                      ?disabled=${!!this.busy}
                      @click=${() => this.unpin(row, pin)}
                      >Unpin</sl-button
                    >`
                  : canPin && bucket.content_hash && !bucket.pinned
                    ? html`<sl-button
                        size="small"
                        class="pin"
                        ?disabled=${!!this.busy}
                        @click=${() => {
                          // Pinning goes through the reader and its coverage
                          // check, as the device row's exact approval does.
                          this.reading = bucket.content_hash as string;
                        }}
                        >Review and pin</sl-button
                      >`
                    : nothing
              }
            </li>`;
          })}
        </ul>
        <p class="meta">
          A hash shows the files changed, not what changed or whether an agent
          loaded them.
        </p>
      </td>
    </tr>`;
  }

  private approval(row: ExtensionKey): TemplateResult {
    const constraint = row.version_constraint;
    if (row.approval_state === 'unknown' && isPreloopHook(row)) {
      // Preloop's own hook: approved by default, never waiting on a decision.
      return html`<sl-badge variant="neutral" pill class="preloop-managed"
          >Preloop</sl-badge
        >
        <span class="meta">Approved by default</span>`;
    }
    return html`${
      this.canManage
        ? html`<sl-select
            size="small"
            aria-label=${`Approval for ${row.extension_id}`}
            .value=${row.approval_state}
            ?disabled=${!!this.busy}
            @sl-change=${(event: Event) => this.approve(row, event)}
          >
            ${states.map((state) => html`<sl-option value=${state}>${label(state)}</sl-option>`)}
          </sl-select>`
        : html`<span>${label(row.approval_state)}</span>`
    }
    ${
      constraint
        ? html`<span class="meta"
            >Version constraint: <code>${constraint}</code></span
          >`
        : constraint === undefined
          ? html`<span class="meta">Version constraint unavailable</span>`
          : nothing
    }
    ${
      row.approval_state === 'unapproved'
        ? this.enforcementNotice(row)
        : nothing
    }`;
  }

  /** Enforcement is account-wide: only the unfiltered account view has it. */
  private hasEnforcement(): boolean {
    return !this.fingerprint && !this.agentKind && this.canManage;
  }

  /** The real enforcement state for an Unapproved row, replacing a guess. */
  private enforcementNotice(
    row: ExtensionKey
  ): TemplateResult | typeof nothing {
    const status = this.enforcementStatus.get(keyOf(row));
    const live = this.unapprovedHint === keyOf(row);
    if (!status) {
      return live
        ? html`<span class="meta unapproved-hint" role="status"
            >Checking enforcement…</span
          >`
        : nothing;
    }
    if (status.status === 'n_a') return nothing;
    return html`<span
      class="meta unapproved-hint enforcement-${status.status}"
      data-enforcement=${status.status}
      role=${live ? 'status' : nothing}
      >${status.reason}
      ${status.status === 'will_block' ? this.enforcementLink() : nothing}</span
    >`;
  }

  private enforcementLink(): TemplateResult {
    return this.hasEnforcement()
      ? html`<a
          href="#extension-enforcement"
          class="enforcement-link"
          @click=${(event: Event) => {
            event.preventDefault();
            (
              this.renderRoot.querySelector('#extension-enforcement') as
                (HTMLElement & { focusEnable?: () => void }) | null
            )?.focusEnable?.();
          }}
          >Enable</a
        >`
      : html`<a
          class="enforcement-link"
          href=${consoleHref('/console/agents?section=extensions')}
          >Enable in Agents → Extensions → Enforcement</a
        >`;
  }

  /** Fetch status for Unapproved rows on this page, once per decision. */
  private async refreshEnforcementStatus(force = false): Promise<void> {
    if (!this.canView || !this.page) return;
    if (force) this.enforcementStatus = new Map();
    const rows = this.page.items.filter(
      (row) =>
        row.approval_state === 'unapproved' &&
        !this.enforcementStatus.has(keyOf(row))
    );
    const seen = new Set<string>();
    const unique = rows.filter((row) => {
      const key = keyOf(row);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    if (!unique.length) return;
    let statuses: ExtensionEnforcementStatus[];
    try {
      statuses = await this.statusLoader(
        unique.slice(0, 200).map((row) => ({
          agent_kind: row.agent_kind,
          extension_kind: row.extension_kind,
          extension_id: row.extension_id,
        }))
      );
    } catch {
      return;
    }
    const next = new Map(this.enforcementStatus);
    for (const status of statuses)
      next.set(
        JSON.stringify([
          status.agent_kind,
          status.extension_kind,
          status.extension_id,
        ]),
        status
      );
    this.enforcementStatus = next;
  }

  private async copy(text: string): Promise<void> {
    try {
      await this.copier(text);
      this.copied = text;
    } catch {
      this.copied = '';
    }
  }

  /** One command per line, with a copy button. */
  private command(text: string): TemplateResult {
    return html`<div class="command">
      <code>${text}</code
      ><sl-button
        size="small"
        variant="text"
        class="copy copy-command"
        aria-label=${`Copy ${text}`}
        @click=${() => this.copy(text)}
        >${this.copied === text ? 'Copied' : 'Copy'}</sl-button
      >
    </div>`;
  }

  private howApprovalsWork(): TemplateResult {
    return html`<details class="how">
      <summary>How approvals work</summary>
      <ul>
        <li>
          This list shows what is installed. It does not show what an agent
          loaded or ran.
        </li>
        <li>An approval applies to the whole account, on every device.</li>
        <li>
          Unapproved blocks an extension only where Enforcement can stop it.
          Each Unapproved row says whether it is blocked, will be blocked once
          Enforcement is on, or cannot be blocked and why.
        </li>
        <li>
          Approving a name does not check versions. Stored version constraints
          are shown read-only.
        </li>
      </ul>
    </details>`;
  }

  /** Report and sign-in steps, for devices that have not reported recently. */
  private reportSteps(): TemplateResult {
    return html`<div class="steps">
      <p>
        On the device, sign in to this instance, then report from the
        repository:
      </p>
      ${this.command(`preloop auth login --url ${window.location.origin}`)}
      ${this.command('preloop agents discover --report --project .')}
      <p>
        The report sends extension names and hashes and, unless it is turned
        off, the text of each extension with credentials redacted on the device,
        so an approver can read it. Add
        <code>--no-extension-content</code> to keep the text on the device.
      </p>
      <p>Reload this page after reporting.</p>
    </div>`;
  }

  private reasonItem(reason: ReasonText, code: string): TemplateResult {
    return html`<li class="reason" data-code=${code}>
      <p>${reason.text}</p>
      <p>${reason.step}</p>
      ${reason.command ? this.command(reason.command) : nothing}
      <code class="code">${code}</code>
    </li>`;
  }

  /** Name what the scan found but could not open. The scan itself finished. */
  private unreadRows(): TemplateResult | typeof nothing {
    const unread = (this.page?.items ?? [])
      .map((row) => ({ row, problem: readProblem(row) }))
      .filter((item) => UNREAD_FILES.has(item.problem));
    if (!unread.length) return nothing;
    return html`<p>
        ${unread.length === 1 ? 'This extension was' : 'These extensions were'}
        found but not read:
      </p>
      <ul class="reasons unread">
        ${unread.map(
          ({ row, problem }) =>
            html`<li class="reason">
              <p><strong>${displayName(row)}</strong></p>
              <p>${readAdvice(problem)}</p>
            </li>`
        )}
      </ul>`;
  }

  private coverageStatus(): TemplateResult | typeof nothing {
    const page = this.page;
    if (!page) return nothing;
    const devices = page.coverage ?? [];
    const label =
      page.completeness === 'complete'
        ? 'Complete'
        : page.completeness === 'partial'
          ? 'Scan partial'
          : 'Coverage unknown';
    // Literal variants per state; computed badge variants are not allowed.
    const badge =
      page.completeness === 'complete'
        ? html`<sl-badge variant="success" pill class="coverage-badge"
            >${label}</sl-badge
          >`
        : page.completeness === 'partial'
          ? html`<sl-badge variant="warning" pill class="coverage-badge"
              >${label}</sl-badge
            >`
          : html`<sl-badge variant="neutral" pill class="coverage-badge"
              >${label}</sl-badge
            >`;
    const one = devices.length === 1 ? devices[0] : null;
    return html`<details class="coverage" data-state=${page.completeness}>
      <summary>
        ${this.agentKind && !this.fingerprint ? html`<span class="meta">Account coverage (all agent kinds)</span>` : nothing}
        ${badge}
        ${
          one
            ? html`<span class="meta inline"
                >Device ${one.fingerprint.slice(0, 8)} · Collector
                ${one.collector_version || 'unknown'}</span
              >`
            : nothing
        }
      </summary>
      <div class="coverage-body">
        ${
          page.completeness === 'complete'
            ? html`<p>
                Every reporting device scanned all extension locations.
              </p>`
            : page.completeness === 'partial'
              ? html`<p>
                  Some extensions could not be read. Extensions seen before stay
                  listed; others may be missing.
                </p>`
              : html`<p>
                  The reports do not show whether every extension was scanned.
                </p>`
        }
        ${this.unreadRows()}
        ${devices.map((device) => this.deviceCoverage(device, devices.length > 1))}
        ${
          !devices.length
            ? html`<p>No device has reported extensions yet.</p>
                ${this.reportSteps()}`
            : nothing
        }
      </div>
    </details>`;
  }

  private deviceCoverage(
    device: ExtensionCoverage,
    heading: boolean
  ): TemplateResult {
    const old = collectorTooOld(device.collector_version);
    const stale = reportStale(device);
    const reasons = device.reasons.filter(
      // Updating fixes these; the too-old item already says so.
      (code) => !(old && code.startsWith('extension_unsupported'))
    );
    return html`<section class="device" data-fingerprint=${device.fingerprint}>
      ${
        heading
          ? html`<h4>
              Device ${device.fingerprint.slice(0, 8)}
              <span class="meta inline"
                >Collector ${device.collector_version || 'unknown'} ·
                ${label(device.completeness)}</span
              >
            </h4>`
          : nothing
      }
      <p class="meta">
        ${
          device.reported_at
            ? html`Last report
                <span title=${device.reported_at}
                  >${formatRelativeTime(device.reported_at)}</span
                >`
            : 'Report time unknown'
        }
      </p>
      ${
        old || reasons.length
          ? html`<ul class="reasons">
              ${old ? this.reasonItem(COLLECTOR_TOO_OLD, 'collector_too_old') : nothing}
              ${reasons.map((code) => this.reasonItem(reasonText(code), code))}
            </ul>`
          : device.completeness !== 'complete'
            ? html`<p>This device did not report a reason.</p>`
            : nothing
      }
      ${
        stale || (device.completeness === 'unknown' && !old)
          ? html`<p>
                ${stale ? 'This device has not reported in eight days (the longest schedule plus one day of grace).' : 'Report again to establish coverage.'}
              </p>
              ${this.reportSteps()}`
          : nothing
      }
      ${
        device.reasons.length && !stale
          ? html`<p class="meta">
              Each code above shows the reason, not the file. Run the local
              check on the device to see which file failed.
            </p>`
          : nothing
      }
    </section>`;
  }

  private summary(): TemplateResult | typeof nothing {
    const page = this.page;
    if (!page) return nothing;
    const counts = new Map<string, number>();
    for (const row of page.items)
      counts.set(row.extension_kind, (counts.get(row.extension_kind) ?? 0) + 1);
    const devices = page.coverage ?? [];
    const times = devices
      .map((device) => device.reported_at)
      .filter((value): value is string => !!value)
      .sort();
    const last = times[times.length - 1];
    const kinds = [...counts.entries()]
      .sort((a, b) => b[1] - a[1])
      .map(
        ([kind, count]) =>
          `${count} ${(EXTENSION_KIND_LABELS[kind as ExtensionKey['extension_kind']] ?? label(kind)).replace(/^(?!MCP)./, (c) => c.toLowerCase())}${count === 1 ? '' : 's'}`
      )
      .join(', ');
    return html`<div class="summary">
      <span class="summary-text" aria-live="polite"
        >${page.items.length}${page.next_cursor ? '+' : ''}
        ${this.stateFilter === NEEDS_DECISION ? 'matching ' : ''}${page.items.length === 1 && !page.next_cursor ? 'extension' : 'extensions'}${kinds ? html` (${kinds})` : nothing}
        · ${devices.length} ${devices.length === 1 ? 'device' : 'devices'}
        reporting${this.agentKind && !this.fingerprint ? ' across all agent kinds' : ''}${
          last
            ? html` · Last report
                <span title=${last}>${formatRelativeTime(last)}</span>`
            : nothing
        }</span
      >
      ${this.coverageStatus()}
      <!-- The table heading is hidden on narrow screens; keep the help reachable. -->
      <div class=${page.items.length ? 'how-narrow' : 'how-always'}>
        ${this.howApprovalsWork()}
      </div>
    </div>`;
  }

  private skeleton(): TemplateResult {
    return html`<div
      class="skeleton"
      role="status"
      aria-label="Loading extensions"
    >
      ${Array.from({ length: 6 }, () => html`<sl-skeleton effect="pulse"></sl-skeleton>`)}
    </div>`;
  }

  private extensionIdentity(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult {
    const details = row.details;
    const purpose = extensionPurpose(row);
    const kind =
      EXTENSION_KIND_LABELS[row.extension_kind] ?? label(row.extension_kind);
    const bundled = details?.bundles ? bundleSummary(row) : '';
    const name = displayName(row);
    const versions =
      'fingerprint' in row ? (row.version ? [row.version] : []) : row.versions;
    if (row.extension_id === REDACTED_ID && isEvidenceOnly(row))
      return html`<strong>Name withheld</strong>
        <span class="meta kind-line"
          >${agentKindLabel(row.agent_kind)} · ${kind} · tool details are off in
          the Claude organization block</span
        >`;
    const problem = readProblem(row);
    return html`<strong title=${row.extension_id}>${name}</strong>
      ${details?.name && details.name !== row.extension_id ? html`<span class="meta">${row.extension_id}</span>` : nothing}
      ${
        purpose
          ? html`<p class="description">${purpose}</p>`
          : details?.description_withheld
            ? html`<span class="meta">Description withheld for privacy</span>`
            : nothing
      }
      <span class="meta kind-line"
        >${agentKindLabel(row.agent_kind)} ·
        ${kind}${versions.length ? html` · ${versions.join(', ')}` : nothing}${bundled ? html` · ${bundled}` : nothing}</span
      >
      ${details?.skill_origin ? html`<span class="meta">Linked from ${skillOrigin(details.skill_origin)}</span>` : nothing}
      ${problem ? html`<span class="meta">Not read. ${readAdvice(problem)}</span>` : nothing}
      ${details?.invocation && row.extension_kind !== 'hook' ? html`<span class="invocation">${details.invocation}</span>` : nothing}`;
  }

  /** What it can do, in plain words. Nothing is shown for an old server. */
  private capabilityList(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult | typeof nothing {
    const caps = row.capabilities;
    if (!caps?.length) return nothing;
    return html`<ul class="caps" aria-label="What it can do">
      ${caps.map(
        (cap) =>
          html`<li class=${cap.key === 'unknown' ? 'cap unknown' : 'cap'}>
            ${cap.key === 'unknown' && cap.label === 'Unknown' ? 'Not known' : cap.label}
          </li>`
      )}
    </ul>`;
  }

  private sourceCell(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult {
    if (isEvidenceOnly(row))
      return html`Seen in telemetry<span class="meta"
          >Reported by the seat’s Claude Code</span
        >`;
    const source = extensionSource(row);
    return html`${source.label}${source.detail ? html`<span class="meta">${source.detail}</span>` : nothing}`;
  }

  /** Toggle for a plugin's bundled skills, when they are on this page. */
  private bundleToggle(
    row: InstalledExtension | ExtensionAggregate,
    count: number
  ): TemplateResult | typeof nothing {
    if (!count) return nothing;
    const key = detailKey(row);
    const open = this.openBundles.has(key);
    return html`<sl-button
      size="small"
      variant="text"
      class="bundle-toggle"
      aria-expanded=${open ? 'true' : 'false'}
      @click=${() => {
        const next = new Set(this.openBundles);
        if (open) next.delete(key);
        else next.add(key);
        this.openBundles = next;
      }}
      >${open ? 'Hide' : 'Show'} ${count} bundled
      ${count === 1 ? 'skill' : 'skills'}</sl-button
    >`;
  }

  private detailsToggle(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult {
    return html`<sl-button
      size="small"
      variant="text"
      class="toggle-details toggle-hashes"
      aria-expanded=${this.expanded === detailKey(row) ? 'true' : 'false'}
      aria-label=${`Details for ${row.extension_id}`}
      @click=${() => this.toggle(row)}
      >Details<span class="sr-only"> for ${row.extension_id}</span></sl-button
    >`;
  }

  private async loadDetailDevices(
    row: ExtensionKey,
    append = false
  ): Promise<void> {
    const key = detailKey(row);
    try {
      const page = await this.deviceLoader(
        row,
        append ? (this.deviceCursor ?? undefined) : undefined
      );
      if (this.expanded !== key) return;
      const devices = page.items.filter(
        (item): item is InstalledExtension => 'fingerprint' in item
      );
      this.detailDevices = append
        ? [...this.detailDevices, ...devices]
        : devices;
      this.deviceCursor = page.next_cursor;
    } catch {
      if (this.expanded === key)
        this.deviceError = 'Device details could not be loaded.';
    }
  }

  /**
   * The content behind one reported hash, read on request.
   *
   * Reading is an audited action on the server, so nothing loads when a row
   * expands: the viewer is mounted only after the reader asks for one hash.
   */
  protected renderExtensionContentViewer(
    row: InstalledExtension | ExtensionAggregate,
    contentHash: string | null,
    scopes: InstalledExtension['scope'][]
  ): TemplateResult | typeof nothing {
    if (!contentHash || !this.canManage || row.extension_kind === 'mcp_server')
      return nothing;
    const reading = this.reading === contentHash;
    return html`<div class="content-reader">
      <code title=${contentHash}>${shortHash(contentHash)}</code>
      <sl-button
        size="small"
        variant="text"
        class="read-content"
        aria-pressed=${reading ? 'true' : 'false'}
        @click=${() => {
          this.reading = reading ? '' : contentHash;
        }}
        >${reading ? 'Hide content' : 'Read content'}
        (${scopes.length ? scopes.map(label).join(', ') : 'Scope unavailable'})</sl-button
      >
      ${
        reading
          ? html`<extension-content-viewer
              .extension=${row}
              .contentHash=${contentHash}
              .pinnedHashes=${this.pins.map((pin) => pin.content_hash)}
              .canManage=${this.canManage}
              .busy=${!!this.busy}
              .loader=${this.contentLoader}
              @approve-content=${(
                event: CustomEvent<{ contentHash: string }>
              ) => this.approveContent(row, event.detail.contentHash)}
            ></extension-content-viewer>`
          : nothing
      }
    </div>`;
  }

  /**
   * Open the content behind a device's hash for approval. Approving exact
   * content always goes through the reader, which states what the hash covers
   * and asks for an acknowledgement when the reader cannot see all of it.
   */
  private async reviewExact(row: InstalledExtension): Promise<void> {
    if (this.expanded !== detailKey(row)) await this.toggle(row);
    this.reading = row.content_hash ?? '';
  }

  /** Approve the exact content on screen: the pin is the hash being read. */
  private approveContent(row: ExtensionKey, contentHash: string): void {
    void this.act(row, async () => {
      if (row.approval_state !== 'approved' || !this.pins.length)
        return this.updater(row, 'approved', contentHash);
      // Approving new content replaces older pins unless asked to keep them.
      const choice = await this.approveAsker({
        name: row.details?.name || row.extension_id,
        kind: row.extension_kind,
        extension: row,
        hashes: [contentHash],
        hasPins: true,
        pinOnly: true,
        title: `Approve this content of ${row.extension_id}`,
      });
      if (!choice) return;
      // Keep both: add a pin. Otherwise the approve replaces the old pins.
      if (choice.keepExistingPins)
        return this.pinAdder(row, contentHash).then(() => undefined);
      return this.updater(row, 'approved', contentHash);
    });
  }

  private async loadContentNotice(): Promise<void> {
    try {
      const [settings, admin] = await Promise.all([
        this.contentSettingsLoader(),
        this.contentAccessLoader(),
      ]);
      this.contentNotice = admin && settings.notice_pending ? settings : null;
    } catch {
      this.contentNotice = null;
    }
  }

  private async acknowledgeContentNotice(): Promise<void> {
    this.contentNotice = null;
    try {
      await this.contentSettingsSaver({ acknowledge_notice: true });
    } catch {
      // The banner returns on the next visit; nothing else depends on it.
    }
  }

  /** One-time notice to administrators about the new data class. */
  private contentBanner(): TemplateResult | typeof nothing {
    const notice = this.contentNotice;
    if (!notice) return nothing;
    return html`<div class="content-notice" role="status">
      <p>
        <strong>Extension content is now collected for review.</strong>
        Devices that report with a current CLI also upload the text of skills,
        commands, hook commands and plugin files, redacted on the device, so an
        approver can read what they approve. Inventory reported before this
        release is unchanged and has no content. The account setting
        <strong>Collect extension content for review</strong> is
        ${notice.collect_enabled ? 'on' : 'off'}.
      </p>
      <div class="content-notice-actions">
        <a href="/console/settings/account#extension-content"
          >Open the setting</a
        >
        <a
          href="https://docs.preloop.ai/guide/agent-discovery-reporting/#extension-content"
          target="_blank"
          rel="noopener"
          >What is collected</a
        >
        <sl-button
          size="small"
          class="dismiss-content-notice"
          @click=${() => this.acknowledgeContentNotice()}
          >Dismiss</sl-button
        >
      </div>
    </div>`;
  }

  /** Publisher, licence, version and tooling facts, as one definition list. */
  private facts(row: InstalledExtension | ExtensionAggregate): TemplateResult {
    const details = row.details;
    const versions =
      'fingerprint' in row ? (row.version ? [row.version] : []) : row.versions;
    const items: Array<[string, string]> = [];
    if (details?.author) items.push(['Publisher', details.author]);
    if (details?.marketplace) items.push(['Marketplace', details.marketplace]);
    if (details?.plugin) items.push(['Bundled by', details.plugin]);
    if (details?.homepage_host) items.push(['Homepage', details.homepage_host]);
    if (details?.repository_host)
      items.push(['Repository', details.repository_host]);
    if (versions.length) items.push(['Versions seen', versions.join(', ')]);
    if (details?.license) items.push(['Licence', details.license]);
    if (details?.modified_at)
      items.push(['Last modified', details.modified_at]);
    if (details?.tools_declared || details?.allowed_tools?.length)
      items.push([
        'Allowed tools',
        details.allowed_tools?.length
          ? details.allowed_tools.join(', ')
          : 'None declared',
      ]);
    if (details?.script_count != null && row.extension_kind !== 'plugin')
      items.push(['Bundled scripts', String(details.script_count)]);
    if (details?.hook_events?.length && !details.bundle_names)
      items.push(['Hook events', details.hook_events.join(', ')]);
    if (details?.transport)
      items.push(['Transport', details.transport.toUpperCase()]);
    if (details?.command) items.push(['Starts', details.command]);
    if (details?.url_host) items.push(['Host', details.url_host]);
    return items.length
      ? html`<dl class="facts">
          ${items.map(
            ([term, value]) =>
              html`<dt>${term}</dt>
                <dd>${value}</dd>`
          )}
        </dl>`
      : html``;
  }

  /** The names of what a plugin bundles. */
  private bundleNames(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult | typeof nothing {
    const names = row.details?.bundle_names;
    if (!names) return nothing;
    const groups = (
      [
        ['Skills', names.skills],
        ['Commands', names.commands],
        ['Agents', names.agents],
        ['MCP servers', names.mcp_servers],
        ['Hook events', row.details?.hook_events],
      ] as Array<[string, string[] | undefined]>
    ).filter(([, values]) => values?.length);
    if (!groups.length) return nothing;
    return html`<dl class="facts bundle-names" aria-label="Plugin contents">
      ${groups.map(
        ([term, values]) =>
          html`<dt>${term}</dt>
            <dd>${(values ?? []).join(', ')}</dd>`
      )}
    </dl>`;
  }

  private detailsRow(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult {
    const details = row.details;
    const quote = (value: string): string =>
      "'" + value.replace(/'/g, "'\"'\"'") + "'";
    const agent =
      row.agent_kind === 'claude_code'
        ? 'claude-code'
        : row.agent_kind === 'codex' || row.agent_kind === 'codex_cli'
          ? 'codex-cli'
          : row.agent_kind;
    const command = `preloop agents extensions show ${row.extension_kind} ${quote(row.extension_id)} --agent ${quote(agent)}`;
    const devices = 'fingerprint' in row ? [row] : this.detailDevices;
    const hashes =
      'fingerprint' in row
        ? [{ content_hash: row.content_hash ?? null, scopes: [row.scope] }]
        : (row.content_hashes ?? []);
    return html`<tr class="extension-details">
      <td colspan=${this.columnCount()}>
        ${'fingerprint' in row ? html`<p>Source: ${SOURCE_LABELS[row.source_kind] ?? label(row.source_kind)} · Enabled: ${label(row.enabled)}</p>` : nothing}
        ${this.facts(row)}
        ${details?.bundles ? html`<p class="plugin-contents">Plugin contents: ${details.bundles.skills} ${details.bundles.skills === 1 ? 'skill' : 'skills'}, ${details.bundles.commands} ${details.bundles.commands === 1 ? 'command' : 'commands'}, ${details.bundles.hooks} ${details.bundles.hooks === 1 ? 'hook' : 'hooks'}, ${details.bundles.mcp_servers} MCP ${details.bundles.mcp_servers === 1 ? 'server' : 'servers'}, ${details.bundles.agents} ${details.bundles.agents === 1 ? 'agent' : 'agents'}</p>` : nothing}
        ${this.bundleNames(row)}
        ${
          details?.hook_matchers?.length
            ? html`<ul aria-label="Hook matchers">
                ${details.hook_matchers.map(
                  (group) =>
                    html`<li>
                      <strong
                        >${group.matcher_withheld ? 'Matcher withheld for privacy' : group.matcher || 'All tools / no matcher'}</strong
                      >: ${group.count} commands
                      <ul>
                        ${group.commands.map((command) => html`<li><code>${command.executable}</code>${command.preloop_managed ? ' (Preloop-managed)' : ''}${command.script ? (command.in_project ? ' · script in the project' : ' · runs a script file') : ''}</li>`)}
                      </ul>
                    </li>`
                )}
              </ul>`
            : nothing
        }
        ${!('fingerprint' in row) ? html`<p>Installed on ${row.device_count} ${row.device_count === 1 ? 'device' : 'devices'}. Metadata above is from the latest matching report.</p>` : nothing}
        ${
          devices.length
            ? html`<ul aria-label="Device locations">
                ${devices.map(
                  (device) =>
                    html`<li>
                      <a href=${fleetHref(`fp:${device.fingerprint}`)}
                        >${this.hostname && this.fingerprint === device.fingerprint ? this.hostname : `Device ${device.fingerprint.slice(0, 12)}`}</a
                      >
                      <span>
                        ·
                        ${label(device.scope)}${device.project_ref_hash ? html` · Project <code>${device.project_ref_hash}</code>` : nothing}</span
                      >
                      <span>
                        · Profile
                        ${device.profile_ref === 'current' ? 'current' : device.profile_ref.slice(0, 12)}</span
                      >
                      ${device.content_hash ? html`<div>Content hash: <code>${device.content_hash}</code></div>` : html`<span> · Content hash unavailable</span>`}
                      ${device.source_ref_hash ? html`<div>Source hash: <code>${device.source_ref_hash}</code></div>` : nothing}
                    </li>`
                )}
              </ul>`
            : nothing
        }
        ${this.deviceError ? html`<p role="status">${this.deviceError}</p>` : nothing}
        ${this.deviceCursor ? html`<sl-button size="small" @click=${() => this.loadDetailDevices(row, true)}>More devices</sl-button>` : nothing}
        ${
          hashes.some((bucket) => bucket.content_hash) &&
          this.canManage &&
          row.extension_kind !== 'mcp_server'
            ? html`<p>
                Read the content a device uploaded for a hash. Each read is
                recorded in the audit log.
              </p>`
            : nothing
        }
        ${hashes.map(({ content_hash, scopes }) => {
          const reportedScopes = scopes ?? [
            ...new Set(
              devices
                .filter((device) => device.content_hash === content_hash)
                .map((device) => device.scope)
            ),
          ];
          return this.renderExtensionContentViewer(
            row,
            content_hash,
            reportedScopes
          );
        })}
        ${
          row.extension_kind === 'mcp_server'
            ? html`<p>
                MCP server bodies are not collected. Inspect metadata and
                configuration locations locally on a device that reported this
                server:
              </p>`
            : html`<p>
                Or read the full, unredacted content locally on a device that
                reported this extension:
              </p>`
        }
        ${this.command(command)}
        <p class="meta">
          For project extensions, run from that repository and append --project
          .
        </p>
      </td>
    </tr>`;
  }

  private grouped(): ReturnType<
    typeof groupBundled<InstalledExtension | ExtensionAggregate>
  > {
    const rows = [...(this.page?.items ?? [])].sort(
      (a, b) =>
        a.extension_kind.localeCompare(b.extension_kind) ||
        (a.details?.name || a.extension_id).localeCompare(
          b.details?.name || b.extension_id
        )
    );
    return groupBundled(rows);
  }

  /** The Loaded column exists only once the account has telemetry evidence. */
  private showLoaded(): boolean {
    return !!this.page?.items.some((row) => row.loaded);
  }

  /** Columns of the table header, which full-width rows must span. */
  private columnCount(): number {
    return (
      5 +
      (this.selectable ? 1 : 0) +
      (this.fingerprint ? 0 : 1) +
      (this.showLoaded() ? 1 : 0)
    );
  }

  private sortedRows(): (InstalledExtension | ExtensionAggregate)[] {
    return this.grouped().top;
  }

  private rowWithChildren(
    row: InstalledExtension | ExtensionAggregate
  ): TemplateResult {
    const children = childrenOf(this.grouped().children, row);
    const open = this.openBundles.has(detailKey(row));
    return html`${this.extensionRow(row, children.length)}
    ${disclose(this.expanded === detailKey(row), () => html`${this.detailsRow(row)}${'fingerprint' in row ? nothing : this.hashList(row)}`)}
    ${
      open
        ? children.map(
            (child) =>
              html`${this.extensionRow(child, 0, true)}${disclose(this.expanded === detailKey(child), () => html`${this.detailsRow(child)}${'fingerprint' in child ? nothing : this.hashList(child)}`)}`
          )
        : nothing
    }`;
  }

  private extensionRow(
    row: InstalledExtension | ExtensionAggregate,
    bundled: number,
    child = false
  ): TemplateResult {
    const device = 'fingerprint' in row;
    const firstSeen = row.first_seen_at;
    const classes = [
      this.expanded === detailKey(row) ? 'review-row' : '',
      child ? 'bundled-row' : '',
    ]
      .filter(Boolean)
      .join(' ');
    return html`<tr class=${classes}>
      ${
        this.selectable && !device
          ? html`<td class="selection">
              <input
                type="checkbox"
                aria-label=${`Select ${row.extension_id}`}
                .checked=${this.selected.has(keyOf(row))}
                ?disabled=${this.loading || !!this.busy}
                @change=${() => this.toggleSelection(row)}
              />
            </td>`
          : this.selectable
            ? html`<td class="selection"></td>`
            : nothing
      }
      <td class="identity" data-label="Extension">
        ${this.extensionIdentity(row)}${device && row.id_hashed ? html`<span class="meta">Hashed identifier</span>` : nothing}
        ${this.bundleToggle(row, bundled)}
      </td>
      <td class="source" data-label="Source">${this.sourceCell(row)}</td>
      <td class="capabilities" data-label="What it can do">
        ${this.capabilityList(row)}
      </td>
      ${
        device
          ? nothing
          : isEvidenceOnly(row)
            ? html`<td class="number" data-label="Installed on">
                <span class="meta">No device report</span>
              </td>`
            : html`<td class="number" data-label="Installed on">
                ${row.device_count}
                ${row.device_count === 1 ? 'device' : 'devices'}
                ${row.people_count ? html`<span class="meta">${row.people_count} ${row.people_count === 1 ? 'person' : 'people'}</span>` : nothing}
              </td>`
      }
      <td data-label="First seen" title=${firstSeen ?? nothing}>
        ${firstSeen ? formatRelativeTime(firstSeen) : nothing}
      </td>
      ${this.showLoaded() ? html`<td data-label="Loaded" class="loaded">${loadedCell(row.loaded)}</td>` : nothing}
      <td data-label="Approval">
        ${this.approval(row)}${this.stateBadges(row.effective_state, device ? undefined : row.pin_count, row)}
        ${this.detailsToggle(row)}
        ${
          device &&
          this.canManage &&
          row.content_hash &&
          row.effective_state !== 'approved'
            ? html`<sl-button
                size="small"
                class="approve-exact"
                ?disabled=${!!this.busy}
                @click=${() => this.reviewExact(row)}
                >Review and approve</sl-button
              >`
            : nothing
        }
      </td>
    </tr>`;
  }

  render(): TemplateResult | typeof nothing {
    if (!this.loading && !this.canView && !this.error) return nothing;
    return html`
      ${this.contentBanner()} ${this.summary()}
      ${this.hasEnforcement() ? html`<extension-enforcement id="extension-enforcement" .canManage=${this.canManage} .approvalRevision=${this.approvalRevision} @enforcement-changed=${() => this.refreshEnforcementStatus(true)}></extension-enforcement>` : nothing}
      ${
        this.finding && !this.showFullInventory
          ? html`<div class="bulk finding-context">
              <span
                >${this.page && !this.page.items.length ? 'This installation is no longer reported.' : 'Showing the extension from this finding.'}</span
              >
              <sl-button
                size="small"
                @click=${() => {
                  this.showFullInventory = true;
                  void this.refresh();
                }}
                >Show full inventory</sl-button
              >
            </div>`
          : nothing
      }
      <div class="filters" ?hidden=${!!this.finding && !this.showFullInventory}>
        <label class="search"
          >Search name or description
          <input
            type="search"
            .value=${this.search}
            @input=${(event: Event) => {
              this.search = (event.target as HTMLInputElement).value;
              clearTimeout(this.searchTimer);
              this.searchTimer = setTimeout(() => void this.refresh(), 200);
            }}
          />
        </label>
        ${!this.fingerprint && !this.agentKind && !this.finding ? pinControl('extensions', { state: this.stateFilter === 'needs_decision' ? 'waiting' : this.stateFilter, source_kind: this.sourceFilter, capability: this.capabilityFilter }) : nothing}
        <sl-select
          size="small"
          label="Approval state"
          .value=${this.stateFilter}
          @sl-change=${(event: Event) => {
            this.stateFilter = (event.target as HTMLSelectElement).value;
            void this.refresh();
          }}
        >
          <sl-option value="">All states</sl-option
          ><sl-option value=${NEEDS_DECISION}>Needs a decision</sl-option
          >${filterStates.map((state) => html`<sl-option value=${state}>${label(state)}</sl-option>`)}
        </sl-select>
        <sl-select
          size="small"
          label="Source"
          .value=${this.sourceFilter}
          @sl-change=${(event: Event) => {
            this.sourceFilter = (event.target as HTMLSelectElement).value;
            void this.refresh();
          }}
        >
          <sl-option value="">All sources</sl-option
          >${sources.map((source) => html`<sl-option value=${source}>${SOURCE_LABELS[source]}</sl-option>`)}
        </sl-select>
        <sl-select
          size="small"
          label="Can"
          class="capability-filter"
          .value=${this.capabilityFilter}
          @sl-change=${(event: Event) => {
            this.capabilityFilter = (event.target as HTMLSelectElement).value;
            void this.refresh();
          }}
        >
          <sl-option value="">Anything</sl-option
          >${Object.entries(CAPABILITY_FILTER_LABELS).map(([key, text]) => html`<sl-option value=${key}>${text}</sl-option>`)}
        </sl-select>
        <sl-button
          size="small"
          data-testid="download-policy"
          ?loading=${this.downloading}
          ?disabled=${this.downloading}
          @click=${() => this.downloadPolicy()}
        >
          Download policy file
        </sl-button>
      </div>
      ${this.bulkActions()}
      ${
        this.selectable && !this.agentKind && !this.finding && this.page
          ? html`<inventory-risk-check
              .selected=${this.selected}
              .selection=${this.page.items.filter((row) => this.selected.has(keyOf(row))).map(({ agent_kind, extension_id, extension_kind }) => ({ agent_kind, extension_id, extension_kind }))}
            ></inventory-risk-check>`
          : nothing
      }
      ${this.error ? html`<p role="alert">${this.error} <sl-button size="small" @click=${() => this.refresh()}>Retry</sl-button></p>` : nothing}
      ${this.loading && !this.page ? this.skeleton() : nothing}
      ${
        this.page?.items.length
          ? html`<div class="table-scroll">
              <table aria-label="Installed extensions">
                <thead>
                  <tr>
                    ${this.selectable ? html`<th class="selection"><span class="sr-only">Select</span></th>` : nothing}
                    <th>Extension</th>
                    <th>Source</th>
                    <th>What it can do</th>
                    ${this.fingerprint ? nothing : html`<th class="number">Installed on</th>`}
                    <th>First seen</th>
                    ${this.showLoaded() ? html`<th title="Seats whose Claude Code reported loading it, last 90 days">Loaded</th>` : nothing}
                    <th class="approval-heading">
                      Approval ${this.howApprovalsWork()}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  ${this.sortedRows().map((row) => this.rowWithChildren(row))}
                </tbody>
              </table>
            </div>`
          : this.page &&
              !this.loading &&
              (!this.finding || this.showFullInventory)
            ? this.emptyText &&
              !this.stateFilter &&
              !this.sourceFilter &&
              !this.capabilityFilter &&
              !this.search.trim()
              ? html`<p class="empty">${this.emptyText}</p>
                  ${this.agentKind || !this.page.coverage?.length ? this.reportSteps() : nothing}`
              : this.page.coverage?.length ||
                  this.stateFilter ||
                  this.sourceFilter ||
                  this.capabilityFilter ||
                  this.search.trim()
                ? html`<p class="empty">
                    ${
                      this.stateFilter === NEEDS_DECISION
                        ? html`No matching extensions need a decision.
                            <sl-button
                              size="small"
                              variant="text"
                              @click=${() => {
                                this.stateFilter = '';
                                void this.refresh();
                              }}
                              >Show all states</sl-button
                            >`
                        : 'No extensions reported for this selection.'
                    }
                  </p>`
                : html`<div class="empty-state">
                    <p>No extensions reported yet.</p>
                    ${this.reportSteps()}
                  </div>`
            : nothing
      }
      ${this.page ? html`<div class="footer"><span class="meta">${this.page.items.length} extensions shown</span>${this.page.next_cursor ? html`<sl-button size="small" ?loading=${this.loading} @click=${() => this.refresh(true)}>Load more</sl-button>` : nothing}</div>` : nothing}
    `;
  }
}
