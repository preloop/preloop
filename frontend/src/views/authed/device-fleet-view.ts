import { pinControl, readPinOptions } from '../../components/pin-view';
import { consoleHref, legacyConsolePath } from '../../console-route-aliases';
import { claimedBadge } from '../../utils/claimed-identity';
import { getDiscoveryDevices } from '../../discovery-devices-api';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import type { TemplateResult } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/card/card.js';
import '@shoelace-style/shoelace/dist/components/copy-button/copy-button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import { Router } from '../../router';
import { ConsoleStatus } from '../../controllers/console-status';
import { formatRelativeTime } from '../../utils/date';
import {
  discoveryCoverageText,
  discoveryScheduleText,
  findingAgeText,
  reportCoverageText,
  type RunnerDiscoveryStatus,
} from '../../utils/discovery-freshness';
import {
  extensionAccess,
  getDeviceCoverage,
  getDeviceExtensionCounts,
  type DeviceExtensionCounts,
  type ExtensionCoverage,
} from '../../extension-inventory-api';
import { getRunners } from '../../api';
import { agentKindLabel } from '../../utils/agent-kinds';
import { userHref } from '../../utils/user-href';
import {
  deviceLabel,
  refreshFleetIdentities,
  enrollmentChip,
  fleetFindingTitle,
  extensionFindingLocation,
  extensionFindingHref,
  inventoryLimitation,
  fleetAccess,
  fleetHref,
  claudePolicyStatus,
  getDeviceFleet,
  getFleetDevice,
  SOURCE_RULES,
  FLEET_CHANNELS,
  fleetRuleProblem,
  getFleetDeviceCredentials,
  getFleetRules,
  getFleetRoster,
  replaceFleetRosterCsv,
  type FleetRoster,
  osLabel,
  runnerStateChip,
  saveFleetRules,
  type DeviceFleetPage,
  type DeviceFleetDevice,
  type FleetAgent,
  type FleetFinding,
  type FleetDeviceCredential,
  type FleetRule,
  type FleetRuleName,
} from '../../device-fleet-api';
import '../../components/view-header';
import '../../components/extension-inventory';
import '../../components/extension-context';
import { currentConsoleSession } from '../../console-session';
import { isNewConsole } from '../../utils/console-preferences';
import { keyed } from 'lit/directives/keyed.js';
import './device-coverage';
import '../../components/console-route-skeleton';
import type { ConsoleRouteSkeleton } from '../../components/console-route-skeleton';
import {
  devicesSection,
  devicesSectionShape,
  findingDeviceHref,
  lastSeenList,
  type DevicesSection,
} from './device-routes';
import '../../components/fleet-map';
import { getFleetMap, type FleetMapGraph } from '../../fleet-map-api';
import {
  loadFleetMapWindow,
  windowMinutes,
  type FleetMapWindow,
} from '../../utils/fleet-map-activity';
import { loadViewMode, saveViewMode } from '../../utils/view-mode';
import { reviewRosterCsv, type RosterReview } from '../../roster-review';
import consoleStyles from '../../styles/console-styles.css?inline';

const RUNNER_STATES = ['online', 'busy', 'idle', 'asleep', 'offline', 'never'];
const LIVE_RUNNER_STATES = new Set(['online', 'busy', 'idle']);
type SortKey = 'device' | 'last_seen';
/** The sort choices; the column headers offer the same where they show. */
const SORT_CHOICES: readonly [string, string][] = [
  ['device:asc', 'Device, A to Z'],
  ['device:desc', 'Device, Z to A'],
  ['last_seen:desc', 'Last seen, newest first'],
  ['last_seen:asc', 'Last seen, oldest first'],
];
type FleetView = 'list' | 'canvas';
const VIEW_KEY = 'preloop.device_fleet.view_mode';

const agentHref = (id: string): string =>
  `/console/agents/${encodeURIComponent(id)}`;
const runnerHref = (id: string): string =>
  consoleHref(`/console/settings/runners?runner=${encodeURIComponent(id)}`);

/** How a person came to be listed on a machine, in their terms. */
const USER_SOURCE: Record<string, string> = {
  runner_registrant: 'Registered the runner',
  agent_owner: 'Owns an agent here',
  roster: 'On the roster',
};

/** The paste-able command that onboards a discovered agent on its machine. */
export const onboardCommand = (agent: FleetAgent): string =>
  `preloop agents onboard ${agent.kind}`;

const offlineRunner = (runner: DeviceFleetDevice['runners'][number]): boolean =>
  !LIVE_RUNNER_STATES.has(runner.state);

const isOpen = (finding: FleetFinding): boolean => finding.state === 'open';

/** The fingerprint behind a device key, when it has one. */
const deviceFingerprint = (key: string): string | null =>
  /^fp:[0-9a-f]{64}$/.test(key) ? key.slice(3) : null;

/** Extension filters the list offers and the device card understands. */
const EXTENSION_FILTERS = [
  ['needs_decision', 'Need a decision'],
  ['not_allowed', 'Not allowed, still in use'],
  ['content_changed', 'Changed since approval'],
  ['none', 'None reported'],
] as const;

/** The device page, opened on its Extensions card with ``filter`` applied. */
export const deviceExtensionsHref = (key: string, filter: string): string =>
  `${fleetHref(key)}&extensions=${encodeURIComponent(filter)}`;

/** Whether a device's counts match a list filter value. */
export function matchesExtensionFilter(
  counts: DeviceExtensionCounts | undefined,
  filter: string,
  fingerprinted = true
): boolean {
  if (!filter) return true;
  // A device without a fingerprint cannot report: it is not "none reported".
  if (filter === 'none') return fingerprinted && !counts?.total;
  if (!counts) return false;
  if (filter === 'needs_decision') return counts.needs_decision > 0;
  if (filter === 'not_allowed') return counts.not_allowed > 0;
  if (filter === 'content_changed') return counts.changed > 0;
  return true;
}

type DeviceUser = DeviceFleetDevice['users'][number];

/**
 * One row per person. The same person is often both the runner's
 * registrant and an agent's owner; they are listed once, with every way
 * they relate to the machine.
 */
export function devicePeople(
  device: DeviceFleetDevice
): { user: DeviceUser; relations: string[] }[] {
  const people = new Map<string, { user: DeviceUser; relations: string[] }>();
  for (const user of device.users) {
    const key = user.id ? `id:${user.id}` : `label:${user.label}`;
    const entry = people.get(key) || { user, relations: [] };
    const relation = USER_SOURCE[user.source || ''];
    if (relation && !entry.relations.includes(relation))
      entry.relations.push(relation);
    people.set(key, entry);
  }
  return [...people.values()];
}

/**
 * Hosted agents, governed first. A managed agent reported by both a runner
 * and a discovery candidate is one agent; ungoverned entries stay apart,
 * since each is a separate gap to close.
 */
export function hostedAgents(device: DeviceFleetDevice): {
  governed: FleetAgent[];
  ungoverned: FleetAgent[];
} {
  const governed = new Map<string, FleetAgent>();
  const ungoverned: FleetAgent[] = [];
  for (const agent of device.agents) {
    if (agent.managed_agent_id) {
      if (!governed.has(agent.managed_agent_id))
        governed.set(agent.managed_agent_id, agent);
    } else {
      ungoverned.push(agent);
    }
  }
  return { governed: [...governed.values()], ungoverned };
}

/** The strip above the table, counted from the rows the server returned. */
export function fleetCounts(page: DeviceFleetPage): {
  devices: number;
  governed: number;
  ungoverned: number;
  runnersOffline: number;
  openFindings: number;
} {
  let governed = 0;
  let ungoverned = 0;
  let runnersOffline = 0;
  let openFindings = 0;
  for (const device of page.items) {
    governed += device.agents_onboarded;
    ungoverned += device.agents_not_onboarded;
    runnersOffline += device.runners.filter(offlineRunner).length;
    openFindings += device.findings.filter(isOpen).length;
  }
  return {
    devices: page.summary.devices,
    governed,
    ungoverned,
    runnersOffline,
    openFindings,
  };
}

/** Rule names and one neutral sentence on what each rule cannot show. */
const RULE_COPY: Record<FleetRuleName, { title: string; limitation: string }> =
  {
    traffic_without_runner: {
      title: 'Traffic without a live runner',
      limitation:
        'Based on runner heartbeats and governed traffic Preloop received. A missed heartbeat can look like an offline runner.',
    },
    discovered_not_onboarded: {
      title: 'Discovered agents not onboarded',
      limitation:
        'Discovery is self-reported. Agents on devices without a collector are not listed.',
    },
    agent_quiet: {
      title: 'Enrolled agent quiet',
      limitation:
        'Quiet means no governed traffic was seen. It does not show whether the agent was removed, idle or used outside Preloop.',
    },
    control_drift: {
      title: 'Expected control no longer observed',
      limitation:
        'Compares collector reports with expected controls. A missing or stale report is unknown, not drift.',
    },
    stale_inventory: {
      title: 'Stale runner inventory',
      limitation:
        'Stale means no recent inventory report arrived. It does not describe the device’s current state.',
    },
    unapproved_extension: {
      title: 'Extension needs approval',
      limitation:
        'Opens a finding when reported inventory needs approval, changes approved content, or cannot satisfy a version constraint.',
    },
  };

@customElement('device-fleet-view')
export class DeviceFleetView extends LitElement {
  private readonly accessibilityStatus = new ConsoleStatus(this);
  @state() private active = false;
  @state() private manage = false;
  @state() private loading = true;
  @state() private error = '';
  @state() private notice = '';
  @state() private page: DeviceFleetPage | null = null;
  @state() private device: DeviceFleetDevice | null = null;
  /** Freshness of this device's discovery: latest report and runner schedules. */
  @state() private discovery: {
    coverage: ExtensionCoverage | null;
    runners: Record<string, RunnerDiscoveryStatus>;
  } | null = null;
  @state() private rules: FleetRule[] = [];
  @state() private credentials: FleetDeviceCredential[] = [];
  @state() private credentialsFailed = false;
  @state() private saveError = '';
  private unknownRules: Record<string, unknown> = {};
  @state() private tab =
    new URLSearchParams(location.search).get('tab') || 'devices';
  @state() private search = '';
  @state() private attention = '';
  @state() private runnerState = '';
  @state() private governance = '';
  @state() private rosterState = '';
  @state() private extensionFilter = '';
  /**
   * Present extensions per device fingerprint. Null when the viewer may not
   * read the inventory or the counts could not be loaded: no column then.
   */
  @state() private loadingCounts = false;
  @state() private extensionCounts: Map<string, DeviceExtensionCounts> | null =
    null;
  @state() private roster: FleetRoster | null = null;
  @state() private rosterFile: File | null = null;
  @state() private rosterConfirmed = false;
  /** The chosen file reviewed against the current roster; null while read. */
  @state() private rosterReview: RosterReview | null = null;
  @state() private retainDisplayNames = false;
  @state() private rosterSaving = false;
  @state() private rosterError = '';
  @state() private saving = false;
  @state() private sortKey: SortKey = 'device';
  @state() private sortDescending = false;
  @state() private view: FleetView = 'list';
  @state() private map: FleetMapGraph | null = null;
  @state() private mapLoading = false;
  @state() private mapError = '';
  @state() private mapWindow: FleetMapWindow = loadFleetMapWindow();
  /** Person ids per device key credited through an unverified seat claim. */
  @state() private claimed = new Map<string, Set<string>>();
  @state() private mapIncludeIdle = false;
  /** Users the map is scoped to: node ids for the map, ids for `users=`. */
  @state() private mapUsers: string[] = [];
  private mapUserIds: string[] = [];
  @state() private instanceAdmin = false;
  @state() private userId = '';
  private controller?: AbortController;
  private mapController?: AbortController;
  private routeSearch = location.search;
  /**
   * The rebuilt Devices list, behind the per-person switch. Roster, coverage
   * settings, the map, a fleet device and `?classic=1` keep today's page.
   * So does an explicit `sort=last_seen`: only this list sorts by the latest
   * fleet signal (runner heartbeats included), so that request stays here
   * rather than being read as the rebuilt list's last inventory report.
   */
  private get coverageList(): boolean {
    const params = new URLSearchParams(this.routeSearch);
    return Boolean(
      isNewConsole() &&
      currentConsoleSession()?.enabled &&
      this.tab === 'devices' &&
      !params.get('device') &&
      params.get('view') !== 'canvas' &&
      params.get('classic') !== '1' &&
      !lastSeenList(params)
    );
  }
  private restoreList(search: string): void {
    const params = new URLSearchParams(search);
    const choice = (key: string, values: readonly string[]) => {
      const value = params.get(key) ?? '';
      return values.includes(value) ? value : '';
    };
    // Keep host/person searches and map scope out of copied URLs.
    const saved = history.state?.fleetList;
    this.search = typeof saved?.search === 'string' ? saved.search : '';
    const options = readPinOptions('devices');
    if (options.window) this.mapWindow = options.window as FleetMapWindow;
    this.mapIncludeIdle = saved?.idle ?? options.idle === '1';
    this.mapUsers = Array.isArray(saved?.users) ? saved.users : [];
    this.mapUserIds = Array.isArray(saved?.userIds) ? saved.userIds : [];
    this.runnerState = choice('runner', RUNNER_STATES);
    this.governance = choice('agents', ['governed', 'ungoverned', 'none']);
    this.rosterState = choice('roster', [
      'expected',
      'expected_missing',
      'not_on_roster',
    ]);
    this.extensionFilter = choice(
      'inventory',
      EXTENSION_FILTERS.map(([key]) => key)
    );
    this.attention = choice('attention', ['offline', 'open']);
    this.sortKey = params.get('sort') === 'last_seen' ? 'last_seen' : 'device';
    this.sortDescending = params.get('desc') === '1';
    this.view =
      (choice('view', ['list', 'canvas']) as FleetView) ||
      (loadViewMode(VIEW_KEY, ['list', 'canvas']) as FleetView);
  }

  private listHref(path = fleetHref()): string {
    const url = new URL(path, location.origin);
    // A rebuilt-list sort (`report`, `-label`…) is not this list's to drop.
    const foreignSort =
      this.sortKey === 'device' &&
      !['', 'device', 'last_seen'].includes(url.searchParams.get('sort') ?? '');
    // The Last seen list in the frame keeps a device sort as its own, so a
    // reload, a pin or a device opened from it comes back to the same list.
    // Classic and the switch turned off keep today's address.
    const section = this.frameSection;
    const lastSeen =
      (section === 'last_seen' || section === 'fleet_device') &&
      lastSeenList(new URLSearchParams(this.routeSearch));
    const values: Record<string, string> = {
      runner: this.runnerState,
      agents: this.governance,
      roster: this.rosterState,
      inventory: this.extensionFilter,
      attention: this.attention,
      sort: this.sortKey === 'device' && !lastSeen ? '' : this.sortKey,
      desc: this.sortDescending ? '1' : '',
      list: lastSeen && this.sortKey === 'device' ? 'last_seen' : '',
      // Classic stays Classic while moving between its own sections.
      classic:
        new URLSearchParams(this.routeSearch).get('classic') === '1' ? '1' : '',
    };
    if (foreignSort) {
      delete values.sort;
      delete values.desc;
      delete values.list;
    }
    for (const [key, value] of Object.entries(values)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    if (
      this.view === 'canvas' ||
      Object.entries(values).some(
        ([key, value]) => key !== 'classic' && value
      ) ||
      new URLSearchParams(this.routeSearch).has('view')
    )
      url.searchParams.set('view', this.view);
    else url.searchParams.delete('view');
    return url.pathname + url.search + url.hash;
  }

  /**
   * True from the router's guard until the new entry is written. A render in
   * between must not write the list filters into the entry being left: that
   * entry is where Back returns to.
   */
  private entering = false;
  onBeforeEnter(context: { search: string }): void {
    if (this.redirectFinding(context.search)) return;
    this.entering = true;
    this.headingFocusedFor = '';
    this.routeSearch = context.search;
    this.ruleFocused = '';
    this.restoreList(context.search);
    this.revealedExtensionsFor = '';
    this.tab = new URLSearchParams(context.search).get('tab') || 'devices';
    this.device = null;
    this.rosterFile = null;
    this.rosterReview = null;
    this.rosterConfirmed = false;
    this.retainDisplayNames = false;
    this.rosterError = '';
    this.notice = '';
    if (this.isConnected) void this.load();
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        min-width: 0;
        font-size: var(--console-text-body);
      }
      .content {
        max-width: 90rem;
        margin: 0 auto;
        padding: 0 var(--sl-spacing-large) var(--sl-spacing-2x-large);
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }
      .content.map-content {
        height: var(--fleet-content-height, calc(100dvh - 220px));
        min-height: 0;
        padding: 0;
        gap: 12px;
      }
      .map-content fleet-map:not([fullscreen]) {
        flex: 1 1 0;
        min-height: 0;
        height: auto;
      }
      .map-content .limits {
        flex: none;
        margin: 0;
      }
      .section-lead {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }
      @media (max-width: 600px) {
        .section-lead a.back {
          display: inline-flex;
          align-items: center;
          min-height: 44px;
        }
      }
      .section-body {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-large);
      }
      .view-switch {
        display: inline-flex;
        align-self: flex-end;
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        overflow: hidden;
        margin-bottom: calc(-1 * var(--sl-spacing-small));
      }
      .view-switch button {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        font: inherit;
        font-size: var(--console-text-meta);
        padding: 4px 12px;
        border: 0;
        background: var(--console-button-face);
        color: var(--console-meta-color);
        cursor: pointer;
      }
      /* Phones: the switch wraps under the title; a negative margin there
         pulled the subtitle up under it (390 px). */
      @media (max-width: 640px) {
        .view-switch {
          align-self: flex-start;
          margin-bottom: 0;
        }
      }
      .view-switch button + button {
        border-left: 1px solid var(--console-button-border);
      }
      .view-switch button[aria-pressed='true'] {
        background: var(--console-selected-tint);
        color: var(--console-body-color);
        font-weight: 600;
      }
      a {
        color: var(--console-link-color);
      }
      .section-nav {
        display: flex;
        gap: var(--sl-spacing-large);
        border-bottom: 1px solid var(--console-hairline);
      }
      .section-nav a {
        padding: 8px 0;
        color: var(--console-meta-color);
        text-decoration: none;
        border-bottom: 2px solid transparent;
        margin-bottom: -1px;
      }
      .section-nav a[aria-current='page'] {
        color: inherit;
        font-weight: 600;
        border-bottom-color: var(--sl-color-primary-600);
      }
      /* DESIGN "Strip, not cards": facts about the fleet take one hairline
         row, not a card per number. */
      .strip {
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-medium) var(--sl-spacing-2x-large);
        padding: 12px 0;
        border-block: 1px solid var(--console-hairline);
      }
      .stat {
        display: flex;
        flex-direction: column;
        gap: 2px;
      }
      a.stat {
        color: var(--console-link-color);
        text-decoration: none;
      }
      a.stat:hover,
      a.stat:focus-visible {
        text-decoration: underline;
      }
      .stat-number {
        font-size: var(--console-stat-value);
        font-weight: 600;
        line-height: 1.2;
      }
      .stat-caption,
      .meta {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      .filters {
        display: flex;
        flex-wrap: wrap;
        align-items: end;
        gap: var(--sl-spacing-medium);
      }
      .filters label {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .filters .count {
        margin-left: auto;
        color: var(--console-meta-color);
      }
      input,
      select {
        font: inherit;
        font-size: var(--console-text-body);
        padding: 6px 8px;
        min-height: 36px;
        color: inherit;
        background: var(--console-surface);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      .table-scroll {
        overflow-x: auto;
      }
      .styled-table {
        width: 100%;
        border-collapse: collapse;
      }
      .styled-table td {
        vertical-align: top;
      }
      th button.sort {
        all: unset;
        cursor: pointer;
        font: inherit;
      }
      th button.sort:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
      td.num,
      th.num {
        text-align: right;
      }
      .primary-link {
        font-weight: 600;
      }
      .stack {
        display: flex;
        flex-direction: column;
        gap: 4px;
        align-items: flex-start;
      }
      .inline {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        align-items: center;
      }
      .empty-state {
        min-height: 72px;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        gap: 8px;
        text-align: center;
        color: var(--console-meta-color);
      }
      .empty-command {
        display: inline-flex;
        align-items: center;
        gap: 4px;
      }
      code {
        font-family: var(--sl-font-mono);
        font-size: var(--sl-font-size-small);
      }
      .back {
        font-size: var(--console-text-meta);
      }
      .facts {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px 10px;
        padding: 12px 0;
        border-block: 1px solid var(--console-hairline);
      }
      .sep {
        color: var(--console-meta-color);
      }
      .detail-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(20rem, 1fr));
        gap: var(--sl-spacing-large);
        align-items: start;
      }
      .card-title {
        font-size: var(--console-text-card-title);
        font-weight: 600;
        display: flex;
        align-items: center;
        gap: 8px;
      }
      ul.rows {
        list-style: none;
        margin: 0;
        padding: 0;
      }
      ul.rows > li {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 8px;
        padding: 10px 0;
        border-bottom: 1px solid var(--console-hairline);
      }
      ul.rows > li:last-child {
        border-bottom: 0;
      }
      .row-main {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }
      .subhead {
        margin: var(--sl-spacing-medium) 0 0;
        font-size: var(--console-text-meta);
        font-weight: 600;
        color: var(--console-meta-color);
      }
      .card-empty {
        margin: 0;
        color: var(--console-meta-color);
      }
      details summary {
        cursor: pointer;
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
        font-size: var(--sl-font-size-x-small);
        background: var(--console-page);
        padding: 8px;
        border-radius: var(--sl-border-radius-medium);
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
      .roster-review {
        margin: var(--sl-spacing-medium) 0;
        padding: var(--sl-spacing-medium);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      .roster-review h3 {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-body);
      }
      .roster-review dl {
        display: grid;
        grid-template-columns: minmax(8rem, max-content) 1fr;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-medium);
        margin: 0;
      }
      .roster-review dd {
        margin: 0;
        overflow-wrap: anywhere;
      }
      .roster-review dd ul,
      .roster-review [role='alert'] ul {
        margin: 0;
        padding-left: 1.2em;
      }
      @media (max-width: 767px) {
        .roster-review dl {
          grid-template-columns: 1fr;
        }
        .roster-review dt {
          font-weight: 600;
          margin-top: var(--sl-spacing-x-small);
        }
      }
      .roster-form .check-option {
        display: flex;
        align-items: flex-start;
        gap: 8px;
      }
      .roster-form input[type='checkbox'] {
        flex: none;
        min-height: 16px;
        width: 16px;
        height: 16px;
        margin: 2px 0 0;
      }
      input[type='file'] {
        max-width: 100%;
      }
      summary {
        cursor: pointer;
      }
      .limits {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta);
        margin: 0;
      }
      fieldset {
        border: 0;
        border-bottom: 1px solid var(--console-hairline);
        padding: var(--sl-spacing-large) 0;
        margin: 0;
      }
      legend {
        font-weight: 600;
      }
      fieldset label {
        display: inline-flex;
        gap: 8px;
        align-items: center;
        margin: 8px 16px 8px 0;
      }
      input[type='number'] {
        width: 5rem;
      }
      @media (max-width: 640px) {
        .styled-table thead {
          display: none;
        }
        .styled-table tr,
        .styled-table td {
          display: block;
        }
        .styled-table td {
          border: 0;
          padding: 4px 0;
          text-align: left;
        }
        .styled-table tr {
          padding: 12px 0;
          border-bottom: 1px solid var(--console-hairline);
        }
        .styled-table td[data-label]::before {
          content: attr(data-label) ': ';
          color: var(--console-meta-color);
        }
      }
    `,
  ];
  private hostObserver?: ResizeObserver;
  private sizeFrame?: number;
  // Resizing a descendant during observer delivery can resize this host again.
  // Defer layout writes until the next frame and coalesce repeated notifications.
  private scheduleSizeMap = (): void => {
    if (this.sizeFrame !== undefined) return;
    this.sizeFrame = requestAnimationFrame(() => {
      this.sizeFrame = undefined;
      if (this.isConnected) this.sizeMap();
    });
  };
  private sizeMap = (): void => {
    const content = this.shadowRoot?.querySelector<HTMLElement>('.map-content');
    if (!content) return;
    const top = content.getBoundingClientRect().top;
    const bottom = 32;
    content.style.setProperty(
      '--fleet-content-height',
      `${Math.max(300, window.innerHeight - top - bottom)}px`
    );
  };
  /** The rule a finding linked to, focused once its settings have loaded. */
  private ruleFocused = '';
  private focusLinkedRule(): void {
    const hash = location.hash.slice(1);
    if (
      this.tab !== 'settings' ||
      this.loading ||
      !hash.startsWith('rule-') ||
      this.ruleFocused === hash
    )
      return;
    const target = this.shadowRoot?.getElementById(hash);
    if (!target) return;
    this.ruleFocused = hash;
    // In the frame the rule is slotted: wait until the frame shows its body.
    const frame = this.shadowRoot?.querySelector<LitElement>(
      'console-route-skeleton'
    );
    void (frame?.updateComplete ?? Promise.resolve(true)).then(() => {
      if (!target.isConnected) return;
      target.scrollIntoView({ block: 'start' });
      target.focus({ preventScroll: true });
    });
  }
  onAfterEnter(): void {
    this.entering = false;
  }
  /** The entry whose section heading already took focus. */
  private headingFocusedFor = '';
  /**
   * A Devices section entered from a link or a row: once its body shows, focus
   * its heading (a fleet device's name), as the rebuilt device page does.
   * Focus the person moved elsewhere is kept, and a linked rule wins.
   */
  private focusDeviceHeading(): void {
    const section = this.frameSection;
    if (!section || !this.active || this.error) return;
    if (
      section === 'fleet_device'
        ? !this.device || this.loading
        : section === 'map'
          ? this.mapLoading
          : this.loading
    )
      return;
    if (location.hash.startsWith('#rule-')) return;
    const key = section + this.routeSearch;
    if (this.headingFocusedFor === key) return;
    this.headingFocusedFor = key;
    // The link or row that was pressed is gone, so focus fell to the page.
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const frame = this.shadowRoot?.querySelector<ConsoleRouteSkeleton>(
      'console-route-skeleton'
    );
    void frame?.updateComplete.then(() => {
      const now = document.activeElement;
      if (!now || now === document.body) frame.focusHeading();
    });
  }
  protected updated(changes: Map<PropertyKey, unknown>): void {
    this.focusLinkedRule();
    this.focusDeviceHeading();
    if (
      this.hasUpdated &&
      !this.entering &&
      // The rebuilt list owns its address, including sorts this list lacks.
      !this.coverageList &&
      legacyConsolePath(location.pathname) ===
        '/console/settings/device-fleet' &&
      this.tab === 'devices' &&
      !new URLSearchParams(location.search).has('device') &&
      [
        'search',
        'mapUsers',
        'mapIncludeIdle',
        'runnerState',
        'governance',
        'rosterState',
        'extensionFilter',
        'attention',
        'sortKey',
        'sortDescending',
        'view',
      ].some((key) => changes.has(key))
    ) {
      const next = this.listHref(location.href);
      const fleetList = {
        search: this.search,
        idle: this.mapIncludeIdle,
        users: this.mapUsers,
        userIds: this.mapUserIds,
      };
      history.replaceState({ ...history.state, fleetList }, '', next);
    }
    this.scheduleSizeMap();
    this.revealLinkedExtensions();
  }
  /** `extensions=<filter>` from a list link; `all` opens without a filter. */
  private linkedExtensionFilter(): string {
    const value = new URLSearchParams(this.routeSearch).get('extensions');
    return value && value !== 'all' ? value : '';
  }
  /** Device key whose Extensions card was already brought into view. */
  private revealedExtensionsFor = '';
  /** Bring the Extensions card into view once per device a list link opened. */
  private revealLinkedExtensions(): void {
    const device = this.device;
    if (!device || this.revealedExtensionsFor === device.device_key) return;
    if (!new URLSearchParams(this.routeSearch).has('extensions')) return;
    // Discovery facts render above the card; scrolling before they arrive
    // lands short once they push the card down.
    if (!this.discovery) return;
    const card = this.shadowRoot?.querySelector(
      '[data-testid="device-extensions"]'
    );
    if (!card) return;
    this.revealedExtensionsFor = device.device_key;
    // A link lands on its target; it does not animate there.
    card.scrollIntoView({ block: 'start' });
  }
  connectedCallback(): void {
    super.connectedCallback();
    if (this.redirectFinding(this.routeSearch)) return;
    this.restoreList(this.routeSearch);
    this.hostObserver = new ResizeObserver(this.scheduleSizeMap);
    this.hostObserver.observe(this);
    window.addEventListener('resize', this.scheduleSizeMap);
    void this.load();
  }
  disconnectedCallback(): void {
    this.controller?.abort();
    this.mapController?.abort();
    this.hostObserver?.disconnect();
    window.removeEventListener('resize', this.scheduleSizeMap);
    if (this.sizeFrame !== undefined) cancelAnimationFrame(this.sizeFrame);
    this.sizeFrame = undefined;
    super.disconnectedCallback();
  }

  /** A finding link is moving to its device page: read nothing here. */
  private redirecting = false;
  /**
   * With the new console, one finding on a discovered machine opens on its
   * device page, replacing this address so Back skips the fleet detail.
   */
  private redirectFinding(search: string): boolean {
    const target =
      isNewConsole() && currentConsoleSession()?.enabled
        ? findingDeviceHref(search)
        : null;
    this.redirecting = Boolean(target);
    if (!target) return false;
    history.replaceState(history.state, '', target + location.hash);
    window.dispatchEvent(new PopStateEvent('popstate'));
    return true;
  }
  private async load(): Promise<void> {
    if (this.redirecting) return;
    this.controller?.abort();
    const controller = (this.controller = new AbortController());
    this.loading = true;
    this.error = '';
    try {
      const access = await fleetAccess();
      if (controller.signal.aborted) return;
      if (!access.view) {
        this.active = false;
        Router.go('/console');
        return;
      }
      if (!['devices', 'settings', 'roster'].includes(this.tab))
        this.tab = 'devices';
      this.active = true;
      this.manage = access.manage;
      this.instanceAdmin = access.instanceAdmin === true;
      this.userId = access.userId ?? '';
      if (['settings', 'roster'].includes(this.tab) && !access.manage)
        this.tab = 'devices';
      if (this.coverageList) {
        this.loading = false;
        return;
      }
      const key = new URLSearchParams(this.routeSearch).get('device');
      if (!key && this.tab === 'devices' && this.view === 'canvas') {
        await this.loadMap();
        return;
      }
      // The device page does not need the whole fleet, and a fleet that
      // fails to load must not take a readable device page down with it.
      const [page, device, rules, roster] = await Promise.all([
        key || this.tab !== 'devices'
          ? null
          : getDeviceFleet(controller.signal),
        key ? getFleetDevice(key, controller.signal) : null,
        access.manage && this.tab === 'settings'
          ? getFleetRules(controller.signal)
          : null,
        access.manage && this.tab === 'roster'
          ? getFleetRoster(controller.signal)
          : null,
      ]);
      if (controller.signal.aborted) return;
      await refreshFleetIdentities(
        device ? [device] : page?.items || [],
        page?.unassigned_agents || [],
        controller.signal
      ).catch(() => {
        /* Historical evidence remains readable if current state is unavailable. */
      });
      if (controller.signal.aborted) return;
      this.page = page;
      this.device = device;
      this.discovery = null;
      if (page) void this.loadExtensionCounts(controller.signal);
      void this.loadClaimed(
        device ? [device] : page?.items || [],
        controller.signal
      );
      if (device) void this.loadDiscovery(device, controller.signal);
      this.rules = rules?.items || [];
      this.unknownRules = rules?.unknown || {};
      this.saveError = '';
      this.credentialsFailed = false;
      this.credentials = this.rules.some((rule) =>
        SOURCE_RULES.includes(rule.rule)
      )
        ? await getFleetDeviceCredentials(controller.signal).catch(() => {
            this.credentialsFailed = true;
            return [];
          })
        : [];
      if (controller.signal.aborted) return;
      this.roster = roster;
      if (page && this.view === 'canvas') void this.loadMap();
    } catch (error) {
      if (!controller.signal.aborted)
        this.error =
          error instanceof Error
            ? error.message
            : 'Device fleet could not be loaded. Retry to refresh it.';
    } finally {
      if (!controller.signal.aborted) this.loading = false;
    }
  }
  /**
   * Best effort: the latest report's coverage and each runner's discovery
   * schedule. A device page stays readable when either is unavailable.
   */
  private async loadDiscovery(
    device: DeviceFleetDevice,
    signal: AbortSignal
  ): Promise<void> {
    // One runner list for the account rather than a request per runner.
    const [coverage, records] = await Promise.all([
      // Only fingerprinted devices have discovery reports to describe.
      /^fp:[0-9a-f]{64}$/.test(device.device_key)
        ? getDeviceCoverage(device.device_key.slice(3)).catch(() => null)
        : null,
      device.runners.length ? getRunners().catch(() => []) : [],
    ]);
    if (signal.aborted) return;
    const ids = new Set(device.runners.map((runner) => runner.id));
    const statuses: Record<string, RunnerDiscoveryStatus> = {};
    for (const record of records) {
      const status = record.capabilities?.discovery_status;
      if (ids.has(record.id) && status) statuses[record.id] = status;
    }
    this.discovery = { coverage, runners: statuses };
  }
  /**
   * Best effort, one request for the whole fleet: a member without the
   * inventory permission, or a failed read, keeps the table without the
   * Extensions column.
   */
  private async loadExtensionCounts(signal: AbortSignal): Promise<void> {
    this.loadingCounts = true;
    try {
      const access = await extensionAccess();
      if (signal.aborted) return;
      if (!access.view) {
        this.extensionCounts = null;
        return;
      }
      const counts = await getDeviceExtensionCounts();
      if (!signal.aborted) this.extensionCounts = counts;
    } catch {
      if (!signal.aborted) this.extensionCounts = null;
    } finally {
      if (!signal.aborted) this.loadingCounts = false;
    }
  }
  /** The map is its own request, so a slow graph never holds the table. */
  /** ``quiet``: a background refresh keeps the current map on failure. */
  private async loadMap(quiet = false): Promise<void> {
    this.mapController?.abort();
    const controller = (this.mapController = new AbortController());
    this.mapLoading = true;
    this.mapError = '';
    try {
      const map = await getFleetMap(
        controller.signal,
        windowMinutes(this.mapWindow),
        this.mapIncludeIdle,
        this.mapUserIds
      );
      if (!controller.signal.aborted) this.map = map;
    } catch (error) {
      if (!controller.signal.aborted && !(quiet && this.map))
        this.mapError =
          error instanceof Error
            ? error.message
            : 'The fleet map could not be loaded. Retry to refresh it.';
    } finally {
      if (!controller.signal.aborted) this.mapLoading = false;
    }
  }

  private setView(view: FleetView): void {
    if (view === this.view) return;
    this.view = view;
    saveViewMode(VIEW_KEY, view);
    if (view === 'canvas' && !this.map && !this.mapLoading) void this.loadMap();
    if (view === 'list' && !this.page) void this.load();
  }

  private renderViewSwitch() {
    return html`<div
      class="view-switch"
      role="group"
      aria-label="Device fleet view"
    >
      ${(
        [
          ['list', 'Table', 'table'],
          ['canvas', 'Map', 'diagram-3'],
        ] as const
      ).map(
        ([view, label, icon]) =>
          html`<button
            type="button"
            aria-pressed=${this.view === view ? 'true' : 'false'}
            @click=${() => this.setView(view)}
          >
            <sl-icon name=${icon} aria-hidden="true"></sl-icon>${label}
          </button>`
      )}
    </div>`;
  }

  private renderMap() {
    if (this.mapLoading && !this.map)
      return html`<div class="empty-state" role="status">
        <sl-spinner></sl-spinner> Mapping people, devices, agents and
        providers...
      </div>`;
    if (this.mapError)
      return html`<sl-alert variant="danger" open>
        <strong>Could not load the fleet map</strong><br />
        ${this.mapError}
        <div>
          <sl-button size="small" @click=${() => void this.loadMap()}
            >Retry</sl-button
          >
          ${
            this.frameSection
              ? html`<sl-button
                  size="small"
                  href=${this.sectionBack(this.frameSection)[0]}
                  >Back to Devices</sl-button
                >`
              : html`<sl-button
                  size="small"
                  @click=${() => this.setView('list')}
                  >Back to the table</sl-button
                >`
          }
        </div>
      </sl-alert>`;
    return html`<fleet-map
      wheel-mode="pan"
      .graph=${this.map}
      .activityWindow=${this.mapWindow}
      .includeIdle=${this.mapIncludeIdle}
      .users=${this.mapUsers}
      live
      ?instance-admin=${this.instanceAdmin}
      user-id=${this.userId}
      @fleet-map-window-change=${(
        event: CustomEvent<{ window: FleetMapWindow }>
      ) => {
        this.mapWindow = event.detail.window;
        void this.loadMap();
      }}
      @fleet-map-stale=${() => void this.loadMap(true)}
      @fleet-map-users-change=${(
        event: CustomEvent<{ users: string[]; userIds: string[] }>
      ) => {
        this.mapUsers = event.detail.users;
        this.mapUserIds = event.detail.userIds;
        void this.loadMap();
      }}
      @fleet-map-idle-change=${(
        event: CustomEvent<{ includeIdle: boolean }>
      ) => {
        this.mapIncludeIdle = event.detail.includeIdle;
        void this.loadMap();
      }}
    ></fleet-map>`;
  }

  private async save(event: Event): Promise<void> {
    event.preventDefault();
    if (!this.manage || this.saving) return;
    const problem = this.rules.map(fleetRuleProblem).find(Boolean);
    if (problem) {
      this.notice = '';
      this.saveError = problem;
      return;
    }
    this.saving = true;
    this.saveError = '';
    this.notice = '';
    try {
      const result = await saveFleetRules(
        this.rules,
        this.controller?.signal,
        this.unknownRules
      );
      if (!this.isConnected) return;
      this.rules = result.items;
      this.unknownRules = result.unknown;
      this.notice = 'Alert settings saved.';
    } catch (error) {
      if (this.isConnected)
        this.saveError =
          error instanceof Error ? error.message : 'Could not save settings.';
    } finally {
      this.saving = false;
    }
  }
  private changeRule(index: number, change: Partial<FleetRule>): void {
    this.saveError = '';
    this.rules = this.rules.map((rule, i) =>
      i === index ? { ...rule, ...change } : rule
    );
  }
  private timestamp(value: string | null) {
    return value
      ? html`<time title=${value} datetime=${value}
          >${formatRelativeTime(value)}</time
        >`
      : html`<span class="meta">Never</span>`;
  }
  private runnerChip(state: string) {
    const chip = runnerStateChip(state);
    return html`<sl-badge class="chip" variant=${chip.variant} pill
      >${chip.label}</sl-badge
    >`;
  }
  private person(user: DeviceUser, deviceKey: string) {
    const claimed = !!user.id && !!this.claimed.get(deviceKey)?.has(user.id);
    return html`${
      user.id
        ? html`<a href=${userHref(user.id)}>${user.label}</a>`
        : html`<span>${user.label}</span>`
    }${claimed ? html` ${claimedBadge()}` : nothing}`;
  }
  /**
   * Best effort: which people each device credits only through a Claude
   * seat's unverified email claim. Without it the badges are left out.
   */
  private async loadClaimed(
    devices: DeviceFleetDevice[],
    signal: AbortSignal
  ): Promise<void> {
    const keys = devices
      .map((device) => device.device_key)
      .filter((key) => /^fp:[0-9a-f]{64}$/.test(key));
    if (!keys.length) {
      this.claimed = new Map();
      return;
    }
    try {
      const list = await getDiscoveryDevices({
        fingerprints: keys.map((key) => key.slice(3)),
        signal,
      });
      if (signal.aborted) return;
      const claimed = new Map<string, Set<string>>();
      for (const item of list.items) {
        const ids = item.people.filter((p) => p.claimed).map((p) => p.id);
        if (ids.length) claimed.set(`fp:${item.fingerprint}`, new Set(ids));
      }
      this.claimed = claimed;
    } catch {
      if (!signal.aborted) this.claimed = new Map();
    }
  }
  private setSort(key: SortKey): void {
    if (this.sortKey === key) this.sortDescending = !this.sortDescending;
    else {
      this.sortKey = key;
      // Recency reads newest first; names read A to Z.
      this.sortDescending = key === 'last_seen';
    }
  }
  private sortHeader(key: SortKey, label: string) {
    const active = this.sortKey === key;
    return html`<th
      aria-sort=${active ? (this.sortDescending ? 'descending' : 'ascending') : 'none'}
    >
      <button class="sort" @click=${() => this.setSort(key)}>
        ${label}${active ? (this.sortDescending ? ' ↓' : ' ↑') : ''}
      </button>
    </th>`;
  }
  private filteredDevices(page: DeviceFleetPage): DeviceFleetDevice[] {
    const query = this.search.trim().toLowerCase();
    const devices = page.items.filter(
      (device) =>
        (this.attention !== 'offline' || device.runners.some(offlineRunner)) &&
        (this.attention !== 'open' || device.findings.some(isOpen)) &&
        (!this.runnerState || device.runner_state === this.runnerState) &&
        (!this.rosterState || device.roster_state === this.rosterState) &&
        (!this.extensionCounts ||
          matchesExtensionFilter(
            this.deviceExtensions(device),
            this.extensionFilter,
            deviceFingerprint(device.device_key) !== null
          )) &&
        (!this.governance ||
          (this.governance === 'governed' && device.agents_onboarded > 0) ||
          (this.governance === 'ungoverned' &&
            device.agents_not_onboarded > 0) ||
          (this.governance === 'none' &&
            !device.agents_onboarded &&
            !device.agents_not_onboarded)) &&
        [
          device.hostname,
          device.device_key,
          device.os,
          ...device.users.map((user) => user.label),
          ...device.agents.map(
            (agent) => agent.name || agentKindLabel(agent.kind)
          ),
        ]
          .join(' ')
          .toLowerCase()
          .includes(query)
    );
    const direction = this.sortDescending ? -1 : 1;
    return devices.sort((a, b) =>
      this.sortKey === 'last_seen'
        ? direction *
          ((a.last_seen_at ? Date.parse(a.last_seen_at) : 0) -
            (b.last_seen_at ? Date.parse(b.last_seen_at) : 0))
        : direction * deviceLabel(a).localeCompare(deviceLabel(b))
    );
  }

  private renderStrip(page: DeviceFleetPage) {
    const counts = fleetCounts(page);
    const stat = (
      value: number,
      caption: string,
      testId: string,
      filter = ''
    ) =>
      html`<a
        href=${fleetHref() + '?view=list' + filter}
        class="stat"
        data-testid=${testId}
      >
        <span class="stat-number">${value}</span
        ><span class="stat-caption">${caption}</span>
      </a>`;
    return html`<div class="strip" role="region" aria-label="Fleet summary">
      ${stat(counts.devices, counts.devices === 1 ? 'Device' : 'Devices', 'stat-devices')}
      ${stat(counts.governed, isNewConsole() ? 'Managed agents on devices' : 'Reported onboarded', 'stat-governed', '&agents=governed')}
      ${stat(counts.ungoverned, isNewConsole() ? 'Discovered agents on devices' : 'Ungoverned agents', 'stat-ungoverned', '&agents=ungoverned')}
      ${stat(counts.runnersOffline, 'Runners offline', 'stat-runners-offline', '&attention=offline')}
      ${stat(counts.openFindings, 'Open findings', 'stat-findings', '&attention=open')}
      ${
        page.summary.has_roster
          ? stat(
              page.summary.expected_missing,
              'Expected, never seen',
              'stat-missing',
              '&roster=expected_missing'
            )
          : nothing
      }
    </div>`;
  }

  private renderAgentsCell(device: DeviceFleetDevice) {
    if (!device.agents_onboarded && !device.agents_not_onboarded)
      return html`<span class="meta">None reported</span>`;
    return html`<div class="inline">
      <span>${device.agents_onboarded} reported onboarded</span>
      ${
        device.agents_not_onboarded
          ? html`<sl-badge class="chip" variant="warning" pill
              >${device.agents_not_onboarded} not onboarded</sl-badge
            >`
          : nothing
      }
    </div>`;
  }

  private deviceExtensions(
    device: DeviceFleetDevice
  ): DeviceExtensionCounts | undefined {
    const fingerprint = deviceFingerprint(device.device_key);
    return fingerprint ? this.extensionCounts?.get(fingerprint) : undefined;
  }

  /** Total, then what needs a person, each linked to the filtered card. */
  private renderExtensionsCell(device: DeviceFleetDevice) {
    if (!deviceFingerprint(device.device_key))
      return html`<span
        class="meta"
        title="No discovery fingerprint is available for this device."
        >No fingerprint</span
      >`;
    const counts = this.deviceExtensions(device);
    if (!counts?.total) return html`<span class="meta">None reported</span>`;
    const link = (filter: string, body: unknown, label: string) =>
      html`<a
        href=${this.listHref(deviceExtensionsHref(device.device_key, filter))}
        aria-label=${`${label} on ${deviceLabel(device)}`}
        >${body}</a
      >`;
    const chip = (filter: string, count: number, text: string) =>
      count
        ? link(
            filter,
            html`<sl-badge class="chip" variant="warning" pill
              >${count} ${text}</sl-badge
            >`,
            `${count} ${text}`
          )
        : nothing;
    return html`<div class="inline extensions">
      ${link(
        'all',
        html`<span class="num">${counts.total}</span>
          ${counts.total === 1 ? 'extension' : 'extensions'}`,
        `${counts.total} ${counts.total === 1 ? 'extension' : 'extensions'}`
      )}
      ${chip('needs_decision', counts.needs_decision, 'need a decision')}
      ${chip('not_allowed', counts.not_allowed, 'not allowed')}
      ${
        counts.changed
          ? link(
              'content_changed',
              html`<span class="meta">${counts.changed} changed</span>`,
              `${counts.changed} changed since approval`
            )
          : nothing
      }
    </div>`;
  }

  private renderRow(device: DeviceFleetDevice) {
    const open = device.findings.filter(isOpen).length;
    return html`<tr>
      <td data-label="Device">
        <div class="stack">
          <a
            class="primary-link"
            href=${this.listHref(fleetHref(device.device_key))}
            >${deviceLabel(device)}</a
          >
          <span class="meta">${osLabel(device.os)}</span>
        </div>
      </td>
      <td data-label="People">
        ${
          device.users.length
            ? html`<div class="stack">
                ${devicePeople(device).map(({ user }) =>
                  this.person(user, device.device_key)
                )}
              </div>`
            : html`<span class="meta">Unknown</span>`
        }
      </td>
      <td data-label="Runner">
        <div class="stack">
          ${this.runnerChip(device.runner_state)}
          ${device.runners.map(
            (runner) =>
              html`<a class="meta" href=${runnerHref(runner.id)}
                >${runner.name}</a
              >`
          )}
        </div>
      </td>
      <td data-label="Agents">${this.renderAgentsCell(device)}</td>
      ${
        this.extensionCounts
          ? html`<td data-label="Extensions">
              ${this.renderExtensionsCell(device)}
            </td>`
          : nothing
      }
      <td data-label="Findings" class="num">
        ${
          open
            ? html`<sl-badge class="chip" variant="warning" pill
                >${open} open</sl-badge
              >`
            : html`<span class="meta">None</span>`
        }
      </td>
      <td data-label="Last seen">${this.timestamp(device.last_seen_at)}</td>
    </tr>`;
  }

  private renderDevices() {
    if (this.view === 'canvas') return this.renderMap();
    const page = this.page;
    if (!page) return nothing;
    if (this.extensionFilter && !this.extensionCounts && isNewConsole())
      return this.loadingCounts
        ? html`<sl-skeleton
            aria-label="Loading extension counts"
            effect="none"
          ></sl-skeleton>`
        : html`<p role="status">
            Extension counts are unavailable for this filter.
            <button @click=${() => (this.extensionFilter = '')}>
              Clear filter
            </button>
          </p>`;
    const firstDevice = html`<span
        >No devices yet. A device appears when a runner registers on it or a
        collector reports from it.</span
      >
      <span class="empty-command">
        <code>preloop runner fg</code>
        ${this.copyButton('preloop runner fg', 'Copy runner command')}
      </span>`;
    // No devices: say how to get the first one, even when agents have
    // already been seen in traffic. Filters over nothing would only mislead.
    if (!page.items.length)
      return html`<sl-card class="table-card">
          <div class="empty-state" data-testid="fleet-empty">
            ${firstDevice}
          </div>
        </sl-card>
        ${this.renderUnassigned(page.unassigned_agents)}`;

    const devices = this.filteredDevices(page);
    const filtered = Boolean(
      this.attention ||
      this.search ||
      this.runnerState ||
      this.governance ||
      this.rosterState ||
      (this.extensionCounts && this.extensionFilter)
    );
    return html`${this.renderStrip(page)}
      ${
        isNewConsole()
          ? html`<p class="meta" data-counts-note>
              Agents are counted once per reporting device.
              <a href="/console/agents">Agents</a> counts each one once, with or
              without a device.
            </p>`
          : nothing
      }
      <div class="filters">
        <label
          >Search
          <input
            type="search"
            placeholder="Host, person or agent"
            .value=${this.search}
            @input=${(e: Event) => (this.search = (e.target as HTMLInputElement).value)}
        /></label>
        <label
          >Attention
          <select
            id="attention-filter"
            .value=${this.attention}
            @change=${(e: Event) => (this.attention = (e.target as HTMLSelectElement).value)}
          >
            <option value="">All devices</option>
            <option value="offline">With offline runners</option>
            <option value="open">With open findings</option>
          </select>
        </label>
        <label
          >Runner
          <select
            .value=${this.runnerState}
            @change=${(e: Event) => (this.runnerState = (e.target as HTMLSelectElement).value)}
          >
            <option value="">Any state</option>
            ${RUNNER_STATES.map((state) => html`<option value=${state} .selected=${this.runnerState === state}>${runnerStateChip(state).label}</option>`)}
          </select></label
        >
        <label
          >Agents
          <select
            id="governance-filter"
            .value=${this.governance}
            @change=${(e: Event) => (this.governance = (e.target as HTMLSelectElement).value)}
          >
            <option value="">Any agents</option>
            <option value="governed">With reported onboarded agents</option>
            <option value="ungoverned">With reported ungoverned agents</option>
            <option value="none">No agents reported</option>
          </select>
        </label>
        <label
          >Roster
          <select
            id="roster-filter"
            .value=${this.rosterState}
            @change=${(e: Event) => (this.rosterState = (e.target as HTMLSelectElement).value)}
          >
            <option value="">Any roster state</option>
            <option value="expected">On roster, seen</option>
            <option value="expected_missing">Expected, never seen</option>
            <option value="not_on_roster">Not on roster</option>
          </select>
        </label>
        ${
          this.extensionCounts
            ? html`<label
                >Extensions
                <select
                  id="extensions-filter"
                  .value=${this.extensionFilter}
                  @change=${(e: Event) => (this.extensionFilter = (e.target as HTMLSelectElement).value)}
                >
                  <option value="">Any extensions</option>
                  ${EXTENSION_FILTERS.map(([value, text]) => html`<option value=${value} .selected=${this.extensionFilter === value}>${text}</option>`)}
                </select>
              </label>`
            : nothing
        }
        <label
          >Sort by
          <select
            id="sort-filter"
            .value=${`${this.sortKey}:${this.sortDescending ? 'desc' : 'asc'}`}
            @change=${(e: Event) => {
              const [key, direction] = (
                e.target as HTMLSelectElement
              ).value.split(':');
              this.sortKey = key as SortKey;
              this.sortDescending = direction === 'desc';
            }}
          >
            ${SORT_CHOICES.map(([value, text]) => html`<option value=${value} .selected=${`${this.sortKey}:${this.sortDescending ? 'desc' : 'asc'}` === value}>${text}</option>`)}
          </select>
        </label>
        ${pinControl('devices', { runner: this.runnerState, agents: this.governance, roster: this.rosterState, inventory: this.extensionFilter, attention: this.attention, sort: this.sortKey, desc: this.sortDescending ? '1' : '', list: this.sortKey === 'device' && this.frameSection === 'last_seen' ? 'last_seen' : '', view: this.view })}
        <span class="count" aria-live="polite"
          >${filtered ? `${devices.length} of ${page.total}` : page.total}
          device${page.total === 1 ? '' : 's'}</span
        >
      </div>
      ${
        page.truncated
          ? html`<p class="meta" role="status">
              Showing the first ${page.items.length} of ${page.total} devices.
              Summary counts cover the devices shown.
            </p>`
          : nothing
      }
      <sl-card class="table-card">
        ${
          devices.length
            ? html`<div class="table-scroll">
                <table class="styled-table">
                  <thead>
                    <tr>
                      ${this.sortHeader('device', 'Device')}
                      <th>People</th>
                      <th>Runner</th>
                      <th>Agents</th>
                      ${this.extensionCounts ? html`<th>Extensions</th>` : nothing}
                      <th class="num">Findings</th>
                      ${this.sortHeader('last_seen', 'Last seen')}
                    </tr>
                  </thead>
                  <tbody>
                    ${devices.map((device) => this.renderRow(device))}
                  </tbody>
                </table>
              </div>`
            : html`<div class="empty-state">
                <span>No devices match these filters.</span>
                <sl-button
                  size="small"
                  @click=${() => {
                    this.attention = '';
                    this.search = '';
                    this.runnerState = '';
                    this.governance = '';
                    this.rosterState = '';
                    this.extensionFilter = '';
                  }}
                  >Clear filters</sl-button
                >
              </div>`
        }
      </sl-card>
      ${this.renderUnassigned(page.unassigned_agents)}`;
  }

  private copyButton(
    value: string,
    label: string,
    className = '',
    successLabel = 'Copied'
  ) {
    // Shoelace hides the active icon during feedback. Every slot needs a name.
    const icon = (slot: string, glyph: string) =>
      html`<span slot=${slot}
        ><span aria-hidden="true">${glyph}</span
        ><span class="sr-only">${label}</span></span
      >`;
    return html`<sl-copy-button
      class=${className}
      value=${value}
      copy-label=${label}
      success-label=${successLabel}
    >
      ${icon('copy-icon', '⧉')}${icon('success-icon', '✓')}${icon('error-icon', '×')}
    </sl-copy-button>`;
  }

  private selectRoster(event: Event): void {
    const file = (event.target as HTMLInputElement).files?.[0] || null;
    this.rosterConfirmed = false;
    this.rosterError = '';
    this.notice = '';
    this.rosterFile = null;
    this.rosterReview = null;
    if (file && file.size > 1_048_576) {
      this.rosterError = 'Roster CSV must be at most 1 MiB.';
      return;
    }
    if (file && !file.size) {
      this.rosterError =
        'Choose a CSV with device_ref and platform headers. A header-only CSV clears the roster.';
      return;
    }
    this.rosterFile = file;
    if (!file || !this.roster) return;
    const current = this.roster.total;
    // Read locally only; nothing from the file is sent until Replace.
    void file.arrayBuffer().then(
      (bytes) => {
        if (this.rosterFile === file)
          this.rosterReview = reviewRosterCsv(bytes, current);
      },
      () => {
        if (this.rosterFile === file)
          this.rosterError = 'This file could not be read. Choose it again.';
      }
    );
  }

  private async replaceRoster(event: Event): Promise<void> {
    event.preventDefault();
    if (
      !this.manage ||
      this.rosterSaving ||
      !this.rosterConfirmed ||
      !this.rosterFile ||
      !this.roster
    )
      return;
    const controller = this.controller;
    this.rosterSaving = true;
    this.rosterError = '';
    this.notice = '';
    try {
      const roster = await replaceFleetRosterCsv(
        this.rosterFile,
        this.retainDisplayNames,
        controller?.signal
      );
      if (!this.isConnected || controller?.signal.aborted) return;
      this.roster = roster;
      this.rosterFile = null;
      this.rosterReview = null;
      this.rosterConfirmed = false;
      this.retainDisplayNames = false;
      const input =
        this.shadowRoot?.querySelector<HTMLInputElement>('#roster-file');
      if (input) input.value = '';
      this.page = null;
      this.map = null;
      this.notice = `Roster replaced: ${roster.total} device${roster.total === 1 ? '' : 's'}.`;
    } catch (error) {
      if (this.isConnected && !controller?.signal.aborted) {
        this.rosterError =
          error instanceof Error
            ? error.message
            : 'Roster replacement could not be confirmed. Refresh before retrying.';
        this.rosterConfirmed = false;
      }
    } finally {
      this.rosterSaving = false;
    }
  }

  /**
   * Counts the browser can tell before a replacement, and what it cannot.
   * The roster keeps keyed fingerprints, not references, so no per-machine
   * comparison is shown or guessed.
   */
  private renderRosterReview() {
    const review = this.rosterReview;
    if (!review)
      return html`<p class="meta" role="status" data-testid="roster-review">
        Reading the file…
      </p>`;
    const machines = (n: number): string =>
      `${n.toLocaleString()} machine${n === 1 ? '' : 's'}`;
    const platforms = Object.entries(review.platforms)
      .map(([name, n]) => `${n.toLocaleString()} ${name}`)
      .join(', ');
    const removed = review.clears
      ? `All ${machines(review.current)}: the file has only headers, so it clears the roster.`
      : review.proposed === null
        ? 'Unknown: the file cannot be read as a roster.'
        : review.removesAtLeast
          ? `At least ${machines(review.removesAtLeast)}. Which ones cannot be told here.`
          : 'Unknown. Any machine on the roster that is not in the file is removed.';
    const added =
      review.proposed === null || review.clears
        ? review.clears
          ? 'None.'
          : 'Unknown.'
        : review.addsAtLeast
          ? `At least ${machines(review.addsAtLeast)}. Which ones cannot be told here.`
          : 'Unknown.';
    return html`<section
      class="roster-review"
      aria-labelledby="roster-review-title"
      data-testid="roster-review"
    >
      <h3 id="roster-review-title">Review before replacing</h3>
      <dl>
        <dt>On the roster now</dt>
        <dd data-testid="roster-current">${machines(review.current)}</dd>
        <dt>In this file</dt>
        <dd data-testid="roster-proposed">
          ${
            review.proposed === null
              ? 'Cannot be read as a roster.'
              : `${machines(review.proposed)}${platforms ? ` (${platforms})` : ''}`
          }
        </dd>
        <dt>Removed</dt>
        <dd data-testid="roster-removed">${removed}</dd>
        <dt>Added</dt>
        <dd data-testid="roster-added">${added}</dd>
        <dt>Repeated rows</dt>
        <dd data-testid="roster-duplicates">
          ${
            review.proposed === null
              ? 'Unknown.'
              : review.duplicates.length
                ? html`<ul>
                    ${review.duplicates
                      .slice(0, 5)
                      .map(
                        ([first, repeat]) =>
                          html`<li>
                            Row ${repeat} repeats the device_ref of row
                            ${first}.
                          </li>`
                      )}
                    ${
                      review.duplicates.length > 5
                        ? html`<li>
                            ${review.duplicates.length - 5} more repeated rows.
                          </li>`
                        : nothing
                    }
                  </ul>`
                : 'None.'
          }
        </dd>
      </dl>
      ${
        review.problems.length || review.duplicates.length
          ? html`<div role="alert" data-testid="roster-problems">
              <p>
                The server will refuse this whole file and keep the current
                roster:
              </p>
              <ul>
                ${review.problems.map((text) => html`<li>${text}</li>`)}
                ${review.duplicates.length ? html`<li>A device_ref is repeated.</li>` : nothing}
                ${review.moreProblems ? html`<li>${review.moreProblems} more rows have problems.</li>` : nothing}
              </ul>
            </div>`
          : nothing
      }
      <p class="meta" data-testid="roster-review-limit">
        Which machines this removes or adds cannot be shown before replacing.
        The roster keeps a fingerprint of each device reference, keyed for this
        account, not the reference itself, and there is no preview from the
        server yet. Counts above follow from the totals only. Nothing from the
        file leaves this browser until you replace.
      </p>
    </section>`;
  }

  private renderRoster() {
    if (!this.manage || !this.roster) return nothing;
    return html`<sl-card
      ><div slot="header" class="card-title">Expected device roster</div>
      <p>
        Current roster: ${this.roster.total}
        device${this.roster.total === 1 ? '' : 's'}.
      </p>
      <p>
        Upload a complete CSV snapshot, up to 1 MiB and 5,000 devices. Required
        columns: <code>device_ref,platform</code>. Optional columns:
        <code>primary_user,groups</code>; separate groups with semicolons.
        Platforms: darwin, linux, windows, other, unknown.
      </p>
      <p>
        Device references should match the identifiers reported by your
        collector. The roster describes expected devices; it does not prove that
        software is installed.
      </p>
      <form class="roster-form" @submit=${this.replaceRoster}>
        <p>
          <label for="roster-file">Roster CSV</label><br />
          <input
            id="roster-file"
            type="file"
            accept=".csv,text/csv"
            ?disabled=${this.rosterSaving}
            @change=${this.selectRoster}
          />
        </p>
        <p>
          <label class="check-option"
            ><input
              id="retain-roster-names"
              type="checkbox"
              .checked=${this.retainDisplayNames}
              ?disabled=${this.rosterSaving}
              @change=${(e: Event) => {
                this.retainDisplayNames = (
                  e.target as HTMLInputElement
                ).checked;
                this.rosterConfirmed = false;
              }}
            />
            Retain person and group display names</label
          ><br />
          <span class="meta"
            >Off by default. Device, person and group identifiers are stored as
            tenant-specific hashes. Opting in also stores person and group
            names.</span
          >
        </p>
        ${this.rosterFile ? html`<p role="status">Ready to replace with <strong>${this.rosterFile.name}</strong> (${this.rosterFile.size.toLocaleString()} bytes).</p>` : nothing}
        ${this.rosterFile ? this.renderRosterReview() : nothing}
        <p>
          This replaces the entire roster. Devices omitted from this CSV are
          removed. A CSV containing only headers clears the roster. Invalid or
          duplicate rows reject the whole snapshot.
        </p>
        <p>
          <label class="check-option"
            ><input
              id="roster-confirm"
              type="checkbox"
              .checked=${this.rosterConfirmed}
              ?disabled=${this.rosterSaving || !this.rosterFile || !this.rosterReview}
              @change=${(e: Event) => (this.rosterConfirmed = (e.target as HTMLInputElement).checked)}
            />
            ${
              this.rosterReview?.clears
                ? `I want to clear the roster and remove all ${this.roster.total.toLocaleString()} expected machine${this.roster.total === 1 ? '' : 's'}.`
                : 'I reviewed this file and want to replace the current roster.'
            }</label
          >
        </p>
        ${this.rosterError ? html`<p role="alert">${this.rosterError}</p>` : nothing}
        <sl-button
          id="replace-roster"
          type="submit"
          variant="primary"
          ?loading=${this.rosterSaving}
          ?disabled=${this.rosterSaving || !this.rosterFile || !this.rosterConfirmed}
          >Replace roster</sl-button
        >
      </form>
    </sl-card>`;
  }

  private renderUnassigned(agents: FleetAgent[]) {
    if (!agents.length) return nothing;
    return html`<sl-card>
      <div slot="header" class="card-title">
        Agents not tied to a device
        <sl-badge class="chip" variant="neutral" pill
          >${agents.length}</sl-badge
        >
      </div>
      <p class="meta">
        Seen in traffic or onboarded, but no runner or collector has placed them
        on a machine.
      </p>
      <ul class="rows">
        ${agents.map((agent) => this.renderAgentRow(agent))}
      </ul>
    </sl-card>`;
  }

  private renderAgentRow(agent: FleetAgent) {
    const name = agent.name || agentKindLabel(agent.kind);
    return html`<li>
      <div class="row-main">
        ${
          agent.managed_agent_id
            ? html`<a href=${agentHref(agent.managed_agent_id)}>${name}</a>`
            : html`<span>${name}</span>`
        }
        <span class="meta"
          >${agentKindLabel(agent.kind)}${agent.version ? ` ${agent.version}` : ''}
          · last seen ${this.timestamp(agent.last_seen_at)}
          ${agent.managed_agent_id ? html` · Last reported: ${agent.status}` : nothing}</span
        >
      </div>
      ${
        agent.managed_agent_id
          ? agent.lifecycle_state === 'active'
            ? html`<sl-badge class="chip" variant="success" pill
                >Enrolled</sl-badge
              >`
            : html`<sl-badge class="chip" variant="neutral" pill
                >${enrollmentChip(agent).label}</sl-badge
              >`
          : html`<span class="inline">
              <sl-badge class="chip" variant="warning" pill
                >Not onboarded</sl-badge
              >
              <sl-tooltip
                content="Run this on the machine to put the agent under Preloop"
              >
                ${this.copyButton(onboardCommand(agent), 'Copy onboard command', 'onboard', 'Onboard command copied')}
              </sl-tooltip>
              <code>${onboardCommand(agent)}</code>
            </span>`
      }
    </li>`;
  }

  private renderRunnerDiscovery(runnerId: string) {
    const status = this.discovery?.runners[runnerId];
    if (!status) return nothing;
    return html`<span class="meta" data-testid="device-runner-discovery"
      >${discoveryScheduleText(status)}${
        status.coverage
          ? html`<br />${discoveryCoverageText(status.coverage)}`
          : nothing
      }</span
    >`;
  }

  /** How far the findings below can be trusted: the latest report's coverage. */
  private renderReportCoverage() {
    const coverage = this.discovery?.coverage;
    if (!coverage) return nothing;
    return html`<p class="meta" data-testid="device-report-coverage">
      Latest report ${this.timestamp(coverage.reported_at ?? null)} ·
      ${reportCoverageText(coverage)}
    </p>`;
  }

  private renderDevice(device: DeviceFleetDevice) {
    const { governed, ungoverned } = hostedAgents(device);
    const findings = [...device.findings].sort(
      (a, b) => Number(isOpen(b)) - Number(isOpen(a))
    );
    return html`<div
        class="facts"
        role="region"
        aria-label="Device summary"
        data-testid="device-facts"
      >
        <span>${osLabel(device.os)}</span>
        <span class="sep" aria-hidden="true">·</span>
        ${this.runnerChip(device.runner_state)}
        <span class="sep" aria-hidden="true">·</span>
        <span>Last seen ${this.timestamp(device.last_seen_at)}</span>
        <span class="sep" aria-hidden="true">·</span>
        <span class="meta" title=${device.device_key}
          >${device.device_key.slice(0, 16)}…</span
        >
        ${this.copyButton(device.device_key, 'Copy device key')}
        ${isNewConsole() && currentConsoleSession()?.enabled && /^fp:[0-9a-f]{64}$/.test(device.device_key) ? html`<a href=${'/console/devices/' + device.device_key.slice(3) + '?tab=evidence'}>Check evidence</a>` : nothing}
        <sl-tooltip
          content="Everything here is self-reported by software on the machine."
        >
          <sl-badge class="chip" variant="neutral" pill>Unverified</sl-badge>
        </sl-tooltip>
      </div>
      <div class="detail-grid">
        <sl-card data-testid="device-people">
          <div slot="header" class="card-title">People</div>
          ${
            device.users.length
              ? html`<ul class="rows">
                  ${devicePeople(device).map(
                    ({ user, relations }) =>
                      html`<li>
                        <div class="row-main">
                          ${this.person(user, device.device_key)}
                          <span class="meta">${relations.join(' · ')}</span>
                        </div>
                      </li>`
                  )}
                </ul>`
              : html`<p class="card-empty">
                  Nobody is linked yet. Whoever registers a runner here, or owns
                  an agent onboarded here, is listed.
                </p>`
          }
        </sl-card>
        <sl-card data-testid="device-runners">
          <div slot="header" class="card-title">Runners</div>
          ${
            device.runners.length
              ? html`<ul class="rows">
                  ${device.runners.map(
                    (runner) =>
                      html`<li>
                        <div class="row-main">
                          <a href=${runnerHref(runner.id)}>${runner.name}</a>
                          <span class="meta"
                            >Last heartbeat
                            ${this.timestamp(runner.last_heartbeat ?? null)}</span
                          >
                          ${this.renderRunnerDiscovery(runner.id)}
                        </div>
                        ${this.runnerChip(runner.state)}
                      </li>`
                  )}
                </ul>`
              : html`<div class="card-empty">
                  <p class="card-empty">
                    No runner on this machine. Start one here to see its agents
                    and keep them governed:
                  </p>
                  <span class="empty-command">
                    <code>preloop runner fg</code>
                    ${this.copyButton('preloop runner fg', 'Copy runner command')}
                  </span>
                </div>`
          }
        </sl-card>
      </div>
      <sl-card data-testid="device-agents">
        <div slot="header" class="card-title">
          Hosted agents
          <sl-badge class="chip" variant="neutral" pill
            >${governed.length + ungoverned.length}</sl-badge
          >
        </div>
        ${
          governed.length || ungoverned.length
            ? html`${
                ungoverned.length
                  ? html`<p class="subhead">Not onboarded</p>
                      <ul class="rows" data-testid="device-ungoverned">
                        ${ungoverned.map((agent) => this.renderAgentRow(agent))}
                      </ul>`
                  : nothing
              }
              ${
                governed.length
                  ? html`<p class="subhead">Linked agents</p>
                      <ul class="rows" data-testid="device-governed">
                        ${governed.map((agent) => this.renderAgentRow(agent))}
                      </ul>`
                  : nothing
              }`
            : html`<p class="card-empty">
                No agents reported on this machine. Run
                <code>preloop agents discover --report</code> here to list them.
              </p>`
        }
      </sl-card>
      <sl-card data-testid="device-findings">
        <div slot="header" class="card-title">
          Findings
          ${
            findings.filter(isOpen).length
              ? html`<sl-badge class="chip" variant="warning" pill
                  >${findings.filter(isOpen).length} open</sl-badge
                >`
              : nothing
          }
        </div>
        ${this.renderReportCoverage()}
        ${
          findings.length
            ? html`${findings.some((f) => f.rule === 'unapproved_extension') ? html`<p class="meta">${inventoryLimitation}</p>` : nothing}
                <ul class="rows">
                  ${findings.map(
                    (finding) =>
                      html`<li>
                        <div class="row-main">
                          <span
                            >${
                              finding.rule === 'unapproved_extension' &&
                              finding.device_key &&
                              finding.evidence.extension_id
                                ? html`<a href=${extensionFindingHref(finding)}
                                    >${fleetFindingTitle(finding)}</a
                                  >`
                                : fleetFindingTitle(finding)
                            }</span
                          >
                          ${
                            finding.rule === 'unapproved_extension'
                              ? html`<span class="meta">
                                  ${extensionFindingLocation(finding, device)} ·
                                  First seen
                                  ${this.timestamp(String(finding.evidence.first_seen_at || finding.opened_at))}
                                </span>`
                              : finding.detail
                                ? html`<span class="meta"
                                    >${finding.detail}</span
                                  >`
                                : nothing
                          }
                          <span class="meta"
                            >${
                              isOpen(finding)
                                ? html`<span
                                    data-testid="finding-age"
                                    title=${finding.opened_at}
                                    >${findingAgeText(finding.opened_at)}</span
                                  >`
                                : html`Opened
                                  ${this.timestamp(finding.opened_at)}`
                            }
                            · checked
                            ${this.timestamp(finding.last_evaluated_at)}</span
                          >
                          <details>
                            <summary>Evidence</summary>
                            ${finding.rule !== 'unapproved_extension' && finding.limitation ? html`<p class="meta">${finding.limitation}</p>` : nothing}
                            <pre>
${JSON.stringify(finding.evidence, null, 2)}</pre>
                          </details>
                        </div>
                        <sl-badge
                          class="chip"
                          variant=${isOpen(finding) ? 'warning' : 'neutral'}
                          pill
                          >${finding.state}</sl-badge
                        >
                      </li>`
                  )}
                </ul>`
            : html`<p class="card-empty">No findings for this machine.</p>`
        }
      </sl-card>
      ${
        device.possible_same_machine_as.length
          ? html`<p class="meta" role="note">
              Possibly the same machine as
              ${device.possible_same_machine_as.map(
                (key, index) =>
                  html`${index ? ', ' : ''}<a
                      href=${this.listHref(fleetHref(key))}
                      >${key.slice(0, 16)}…</a
                    >`
              )}.
              Matching hostnames do not prove identity; upgrade the CLI to
              report a fingerprint.
            </p>`
          : nothing
      }
      <sl-card data-testid="device-extensions">
        <div slot="header" class="card-title">Extensions</div>
        ${
          /^fp:[0-9a-f]{64}$/.test(device.device_key)
            ? isNewConsole() && currentConsoleSession()?.enabled
              ? html`<extension-context
                  .session=${currentConsoleSession()}
                  .fingerprint=${device.device_key.slice(3)}
                  .initialFilter=${this.linkedExtensionFilter()}
                  .finding=${findings.find(
                    (f) =>
                      f.rule === 'unapproved_extension' &&
                      f.evidence.extension_id &&
                      f.evidence.kind &&
                      f.evidence.agent_kind &&
                      f.id ===
                        new URLSearchParams(this.routeSearch).get('finding')
                  )}
                ></extension-context>`
              : html`<extension-inventory
                  .fingerprint=${device.device_key.slice(3)}
                  .hostname=${device.hostname || ''}
                  .initialFilter=${this.linkedExtensionFilter()}
                  .finding=${findings.find(
                    (f) =>
                      f.rule === 'unapproved_extension' &&
                      f.evidence.extension_id &&
                      f.evidence.kind &&
                      f.evidence.agent_kind &&
                      f.id ===
                        new URLSearchParams(this.routeSearch).get('finding')
                  )}
                ></extension-inventory>`
            : html`<p class="card-empty">
                No discovery fingerprint is available for this device.
              </p>`
        }
      </sl-card>
      <section aria-label="Device evidence">
        <h3>Device evidence</h3>
        ${device.sources.map(
          (source) =>
            html`<div class="meta">
              Observed by ${source.observer_name || 'Unknown observer'}
              ${claudePolicyStatus(source).map((line) => html`<p>${line}</p>`)}
              <details>
                <summary>Observer ID</summary>
                <code>${source.source_ref || 'Unavailable'}</code>
              </details>
              ${source.received_at ? html`Received ${this.timestamp(String(source.received_at))}` : nothing}
            </div>`
        )}
      </section>
      <details>
        <summary>Raw evidence (${device.sources.length} sources)</summary>
        <pre>${JSON.stringify(device.sources, null, 2)}</pre>
      </details>`;
  }

  private numberField(
    label: string,
    value: number | null | undefined,
    min: number,
    max: number,
    change: (value: number | null) => void,
    required = false
  ) {
    return html`<label
      >${label}<input
        type="number"
        ?required=${required}
        min=${min}
        max=${max}
        .value=${value == null ? '' : String(value)}
        @input=${(e: Event) => {
          const raw = (e.target as HTMLInputElement).value;
          change(raw === '' ? null : Number(raw));
        }}
    /></label>`;
  }
  /** Freshness per reporter source, chosen from the account's device credentials. */
  private renderSources(rule: FleetRule, index: number) {
    const freshness = rule.source_freshness_seconds || {};
    const listed = new Set(this.credentials.map((c) => c.id));
    const sources = [
      ...this.credentials.map((c) => ({
        id: c.id,
        label: `${deviceLabel({ hostname: null, device_key: `fp:${c.binding.workstation_fingerprint}` })} (${c.state})`,
      })),
      // A configured source whose credential is no longer listed stays visible
      // so it can be removed; it is never typed in.
      ...Object.keys(freshness)
        .filter((id) => !listed.has(id))
        .map((id) => ({
          id,
          label: `${this.credentialsFailed ? 'Reporter' : 'Unlisted reporter'} ${id.slice(0, 8)}`,
        })),
    ];
    const set = (id: string, seconds: number | null) => {
      const next = { ...freshness };
      if (seconds === null) delete next[id];
      else next[id] = seconds;
      this.changeRule(index, { source_freshness_seconds: next });
    };
    const failed = this.credentialsFailed
      ? html`<p class="meta" data-testid="sources-failed">
          Device credentials could not be loaded, so reporter sources cannot be
          chosen and stored sources cannot be matched. Reload the page to try
          again.
        </p>`
      : nothing;
    if (!sources.length && this.credentialsFailed) return failed;
    if (!sources.length)
      return html`<p class="meta" data-testid="no-sources">
        No device credentials are available as reporter sources. Issue a device
        credential to set report freshness for this rule.
      </p>`;
    return html`<div data-testid="sources">
      ${failed}
      <p class="meta">Report freshness per reporter source</p>
      ${sources.map(
        (source) =>
          html`<label
              ><input
                type="checkbox"
                data-source=${source.id}
                .checked=${source.id in freshness}
                @change=${(e: Event) =>
                  set(
                    source.id,
                    (e.target as HTMLInputElement).checked ? 86400 : null
                  )}
              />${source.label}</label
            >${
              source.id in freshness
                ? this.numberField(
                    'Fresh for (minutes)',
                    Math.round(freshness[source.id] / 60),
                    1,
                    129600,
                    (minutes) =>
                      minutes !== null && set(source.id, minutes * 60)
                  )
                : nothing
            }`
      )}
    </div>`;
  }
  private renderRule(rule: FleetRule, index: number) {
    const copy = RULE_COPY[rule.rule];
    const change = (patch: Partial<FleetRule>) => this.changeRule(index, patch);
    const passthrough = rule.passthrough || {};
    const expectations = Array.isArray(passthrough.expectations)
      ? passthrough.expectations.length
      : null;
    let thresholds: unknown = nothing;
    if (rule.rule === 'traffic_without_runner')
      thresholds = html`${this.numberField('Traffic window (minutes)', rule.window_minutes, 1, 10080, (v) => v !== null && change({ window_minutes: v }), true)}${this.numberField('Offline grace (minutes)', rule.grace_minutes, 1, 10080, (v) => v !== null && change({ grace_minutes: v }), true)}`;
    else if (rule.rule === 'discovered_not_onboarded')
      thresholds = this.numberField(
        'Not onboarded for (days)',
        rule.days,
        1,
        365,
        (v) => v !== null && change({ days: v }),
        true
      );
    else if (rule.rule === 'agent_quiet')
      thresholds = html`${this.numberField('Quiet for (days)', rule.inactivity_days, 1, 365, (v) => change({ inactivity_days: v }))}${this.numberField('Enrollment grace (minutes)', rule.grace_minutes, 0, 10080, (v) => change({ grace_minutes: v }))}${typeof passthrough.require_fresh_report === 'boolean' ? html`<label><input type="checkbox" data-field="require_fresh_report" .checked=${passthrough.require_fresh_report} @change=${(e: Event) => change({ passthrough: { ...passthrough, require_fresh_report: (e.target as HTMLInputElement).checked } })} />Only with a fresh workstation report</label>` : nothing}`;
    else if (rule.rule === 'stale_inventory')
      thresholds = this.numberField(
        'Inventory fresh for (minutes)',
        rule.inventory_freshness_seconds === undefined
          ? undefined
          : Math.round(rule.inventory_freshness_seconds / 60),
        1,
        129600,
        (v) => v !== null && change({ inventory_freshness_seconds: v * 60 })
      );
    else if (rule.rule === 'control_drift')
      thresholds = html`<p class="meta" data-testid="expectations">
        ${
          expectations === 1
            ? '1 expected control'
            : `${expectations ?? 0} expected controls`
        }
        set by the server.
      </p>`;
    return html`<fieldset
      ?disabled=${this.saving}
      data-rule=${rule.rule}
      id=${'rule-' + rule.rule}
      tabindex="-1"
    >
      <legend>${copy.title}</legend>
      <p class="meta" data-testid="limitation">${copy.limitation}</p>
      <label
        ><input
          type="checkbox"
          data-field="enabled"
          .checked=${rule.enabled}
          @change=${(e: Event) =>
            change({ enabled: (e.target as HTMLInputElement).checked })}
        />Enabled</label
      >
      ${thresholds}
      ${
        SOURCE_RULES.includes(rule.rule)
          ? this.renderSources(rule, index)
          : nothing
      }
      <div
        id=${'rule-' + rule.rule + '-channels'}
        tabindex="-1"
        role="group"
        aria-label="Alert channels"
      >
        ${FLEET_CHANNELS.map(
          (channel) =>
            html`<label
              ><input
                type="checkbox"
                data-channel=${channel}
                .checked=${rule.channels.includes(channel)}
                @change=${(e: Event) =>
                  change({
                    channels: (e.target as HTMLInputElement).checked
                      ? [...rule.channels, channel]
                      : rule.channels.filter((c) => c !== channel),
                  })}
              />${channel}</label
            >`
        )}
      </div>
    </fieldset>`;
  }
  private renderSettings() {
    if (!this.manage) return nothing;
    return html`<sl-card>
      <form @submit=${this.save}>
        <p class="meta">
          Choose which rules are enabled and where alerts go. Alerts go to
          eligible owners and admins, honoring their notification preferences.
        </p>
        ${this.rules.map((rule, index) => this.renderRule(rule, index))}
        ${
          this.saveError
            ? html`<sl-alert
                variant="danger"
                open
                role="alert"
                data-testid="save-error"
              >
                <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
                <strong>Could not save alert settings</strong><br />
                ${this.saveError}
              </sl-alert>`
            : nothing
        }
        <p>
          <sl-button
            type="submit"
            variant="primary"
            ?loading=${this.saving}
            ?disabled=${this.saving || !this.rules.length}
            >Save alert settings</sl-button
          >
        </p>
      </form>
    </sl-card>`;
  }

  private renderError(): TemplateResult {
    return html`<sl-alert variant="danger" open role="alert">
      <sl-icon slot="icon" name="exclamation-octagon"></sl-icon>
      <strong>Could not load the device fleet</strong><br />
      ${this.error}
      <div>
        <sl-button size="small" @click=${() => void this.load()}
          >Try again</sl-button
        >
      </div>
    </sl-alert>`;
  }

  private renderBody() {
    if (this.loading)
      return html`<div class="empty-state" role="status">
        <sl-spinner></sl-spinner>
        <span
          >${this.device || new URLSearchParams(this.routeSearch).get('device') ? 'Loading device…' : 'Loading devices…'}</span
        >
      </div>`;
    if (this.error) return this.renderError();
    if (this.tab === 'settings') return this.renderSettings();
    if (this.tab === 'roster') return this.renderRoster();
    return this.device ? this.renderDevice(this.device) : this.renderDevices();
  }

  /**
   * Roster, coverage settings or Map in the new Devices frame. The fleet body,
   * its reads, gates and forms are today's; only the frame around them is new.
   * With the switch off, or with ``classic=1``, the classic page stays.
   */
  private get frameSection(): DevicesSection | null {
    if (!isNewConsole() || !currentConsoleSession()?.enabled) return null;
    const section = devicesSection(this.routeSearch);
    // A section the gate moved back to the list is no longer a section.
    if (
      (section === 'roster' || section === 'settings') &&
      this.tab !== section
    )
      return null;
    return section;
  }

  /** What the fleet can and cannot prove, under every fleet body. */
  private renderLimits(): TemplateResult {
    return html`<div class="limits" data-testid="fleet-limits">
      <p>
        Self-reported observations, not attestation. Devices without Preloop are
        invisible unless they are on the roster.
      </p>
      <details>
        <summary>What this page can and cannot prove</summary>
        <p>
          Runner heartbeats, collector reports and governed traffic describe
          what Preloop last observed. Sources have independent freshness
          windows; stale or missing reports do not establish a machine's current
          state.
        </p>
        <p>
          The roster supplies an expected inventory. “Expected, never seen”
          means no matching observation is available, not proof that a device is
          offline. Hostname similarities are hints, not verified device
          identity.
        </p>
        <p>
          Nothing here proves that traffic did not bypass Preloop or that all
          agents on a device are governed.
        </p>
      </details>
    </div>`;
  }

  /**
   * Where a section's back link goes. Roster, settings and Map return to the
   * list with the filters the address carried; the Last seen list returns to
   * the rebuilt list with the filters it understands; a fleet device returns
   * to the list it was opened from.
   */
  private sectionBack(section: DevicesSection): [string, string] {
    const back =
      section === 'roster' || section === 'settings' || section === 'map'
        ? new URL('/console/devices' + this.routeSearch, location.origin)
        : new URL(this.listHref(), location.origin);
    back.pathname = '/console/devices';
    back.hash = '';
    for (const key of ['view', 'tab', 'device', 'extensions', 'finding'])
      back.searchParams.delete(key);
    if (section !== 'fleet_device' && lastSeenList(back.searchParams)) {
      back.searchParams.delete('sort');
      back.searchParams.delete('desc');
      back.searchParams.delete('list');
    }
    const fromLastSeen = lastSeenList(back.searchParams);
    if (fromLastSeen) back.searchParams.set('view', 'list');
    return [
      back.pathname + back.search,
      fromLastSeen ? '← Last seen' : '← Devices',
    ];
  }

  private renderSection(section: DevicesSection): TemplateResult {
    const permissions = currentConsoleSession()?.permissions ?? null;
    const shape = devicesSectionShape(
      section,
      permissions,
      this.manage,
      section === 'fleet_device' && this.device && !this.loading
        ? deviceLabel(this.device)
        : undefined
    );
    const busy =
      !this.active ||
      (section === 'map' ? this.mapLoading && !this.map : this.loading);
    const [backHref, backLabel] = this.sectionBack(section);
    return html`<console-route-skeleton .shape=${shape} .busy=${busy}>
      <div slot="lead" class="section-lead">
        <a class="back" href=${backHref}>${backLabel}</a>
        ${
          section === 'map' && this.active
            ? pinControl('devices', {
                view: 'canvas',
                window: this.mapWindow,
                idle: this.mapIncludeIdle ? '1' : '0',
                restricted:
                  this.mapUsers.length > 0 || this.mapUserIds.length > 0,
              })
            : nothing
        }
      </div>
      <div slot="notice">
        ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
      </div>
      ${
        this.error
          ? this.renderError()
          : !busy
            ? html`<div
                class="section-body ${section === 'map' ? 'content map-content' : ''}"
                data-section=${section}
              >
                ${section === 'map' ? this.renderMap() : this.renderBody()}
                ${this.renderLimits()}
              </div>`
            : nothing
      }
    </console-route-skeleton>`;
  }

  render() {
    if (this.redirecting) return nothing;
    const section = this.frameSection;
    if (section) return this.renderSection(section);
    if (!this.active)
      return this.error
        ? html`<div class="content">${this.renderError()}</div>`
        : nothing;
    if (this.coverageList)
      return keyed(this.routeSearch, html`<device-coverage></device-coverage>`);
    const device = this.device;
    const onDevice = Boolean(
      new URLSearchParams(this.routeSearch).get('device')
    );
    return html`<view-header
        headerText=${device ? deviceLabel(device) : 'Device fleet'}
        width="wide"
        .crumbs=${onDevice ? [{ label: 'Devices', href: this.listHref() }] : []}
      >
        ${
          onDevice
            ? html`<a slot="top" class="back" href=${this.listHref()}
                >← Devices</a
              >`
            : nothing
        }
        ${
          !onDevice && this.tab === 'devices'
            ? html`<div slot="main-column">
                ${this.renderViewSwitch()}
                ${
                  this.view === 'canvas'
                    ? pinControl('devices', {
                        view: 'canvas',
                        window: this.mapWindow,
                        idle: this.mapIncludeIdle ? '1' : '0',
                        restricted:
                          this.mapUsers.length > 0 ||
                          this.mapUserIds.length > 0,
                      })
                    : nothing
                }
              </div>`
            : nothing
        }
        <div slot="description">
          ${
            device
              ? 'Who uses this machine, what runs on it, and what Preloop last heard from it.'
              : 'Machines running Preloop software, the agents on them, and who uses them.'
          }
        </div>
      </view-header>
      <div
        class="content ${!onDevice && this.tab === 'devices' && this.view === 'canvas' ? 'map-content' : ''}"
      >
        ${
          onDevice
            ? nothing
            : html`<nav class="section-nav" aria-label="Device fleet sections">
                <a
                  href=${this.listHref()}
                  aria-current=${this.tab === 'devices' ? 'page' : 'false'}
                  >Devices</a
                >${
                  this.manage
                    ? html`<a
                          href=${this.listHref(consoleHref('/console/settings/device-fleet?tab=settings'))}
                          aria-current=${this.tab === 'settings' ? 'page' : 'false'}
                          >Alert settings</a
                        >
                        <a
                          href=${this.listHref(consoleHref('/console/settings/device-fleet?tab=roster'))}
                          aria-current=${this.tab === 'roster' ? 'page' : 'false'}
                          >Roster</a
                        >`
                    : nothing
                }<a href=${consoleHref('/console/settings/runners')}>Runners</a>
              </nav>`
        }
        ${this.notice ? html`<p role="status">${this.notice}</p>` : nothing}
        ${this.renderBody()} ${this.renderLimits()}
      </div>`;
  }
}
