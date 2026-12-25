/**
 * Expected machines compared with authenticated discovery reports.
 *
 * Reads `/agents/discovery-progress` (page or `count=true`) and
 * `/agents/discovery-devices/{fingerprint}/summary`. Both require
 * `view_agents`; the expected list also needs fleet coverage and
 * `view_device_fleet`. A seat count never becomes a machine denominator, a
 * settings receipt never becomes proof of use, and `runtime` stays null
 * until a trusted runtime producer exists.
 */
import { request } from './components/tool-directory';
import type { ConsoleCount, CursorSource } from './console-paging';

export type CoverageState =
  | 'current'
  | 'partial'
  | 'failed'
  | 'unsupported'
  | 'opted_out'
  | 'missing'
  | 'stale'
  | 'unverified';

export type SettingsState =
  | 'locked'
  | 'failed'
  | 'removed'
  | 'manual'
  | 'current'
  | 'missing'
  | 'stale'
  | 'unverified';

export type Channel =
  'organization' | 'mdm' | 'managed_settings' | 'cli' | 'unknown';

/** Runner presence on a machine; `never` means no runner the caller can see. */
export type RunnerState =
  'online' | 'busy' | 'idle' | 'asleep' | 'offline' | 'never';
export type RunnerFilter = RunnerState | 'with_offline';

export interface ExtensionCounts {
  total: number;
  needs_decision: number;
  not_allowed: number;
  changed: number;
}

/** One machine, reporting or expected. No paths, emails or secrets. */
export interface ProgressRow {
  fingerprint: string;
  /** Null when the server does not know the roster. */
  expected: boolean | null;
  state: CoverageState;
  channel: Channel;
  label: string | null;
  owners: number;
  runners: number;
  platform: string | null;
  reporter: string | null;
  observed_at: string | null;
  received_at: string | null;
  completeness: string | null;
  complete_at: string | null;
  first_report_at: string | null;
  first_reporter: string | null;
  bootstrap_state: string | null;
  identity_state: string | null;
  claimed_at: string | null;
  plugin_report_at: string | null;
  discovered: number;
  governed: number;
  settings: SettingsState;
  delivery_platform: string | null;
  delivery_at: string | null;
  receipt_source: 'runner' | 'manual' | null;
  delivery_observed_at: string | null;
  extensions: ExtensionCounts;
  runtime: null;
  load_evidence: 'unavailable';
  next_action: 'managed_settings' | null;
  fleet_key: string | null;
  /** Null when the caller cannot see runners: unknown, not "no runner". */
  runner_state?: RunnerState | null;
  runner_offline?: boolean | null;
  /** Null when fleet findings are not visible to the caller. */
  open_findings?: number | null;
}

export interface ProgressCounts {
  total: number;
  reporting: number;
  expected: number | null;
  matched: number | null;
  missing: number | null;
  missing_device: string | null;
  unmatched: number | null;
  current: number;
  locked: number;
  failed: number;
  channels: Partial<Record<Channel, number>>;
  discovered: number;
  governed: number;
  agents: number;
  not_governed: number;
  roster_source:
    'roster_import' | 'organization_devices' | 'pasted_list' | null;
  unlinked: number;
  window_start: string;
  window_end: string;
  revision: number;
  roster_unavailable: boolean;
  /** Machines per runner presence; null when runners are not visible. */
  runner_states?: Partial<Record<RunnerFilter, number>> | null;
  /** Machines with an open finding; null when findings are not visible. */
  open_findings?: number | null;
  open_finding_total?: number | null;
  /** Machines per inventory filter in the same scope. */
  inventory?: Partial<Record<InventoryFilter, number>>;
}

export interface DeviceSummary extends ProgressRow {
  window_start: string;
  window_end: string;
  policy_revision: number;
  roster_unavailable: boolean;
}

/** The classic fleet list's extension filters, by account decision. */
export const INVENTORY_FILTERS = [
  ['needs_decision', 'Need a decision'],
  ['not_allowed', 'Not allowed, still in use'],
  ['content_changed', 'Changed since approval'],
  ['none', 'None reported'],
] as const;
export type InventoryFilter = (typeof INVENTORY_FILTERS)[number][0];

/** Filters the page and its count share. Empty strings are omitted. */
export interface ProgressQuery {
  query: string;
  scope: '' | 'expected' | 'unmatched';
  state: '' | CoverageState;
  settings: '' | SettingsState;
  channel: '' | Channel;
  governance: '' | 'governed' | 'discovered' | 'unassigned';
  runner: '' | RunnerFilter;
  findings: '' | 'open';
  inventory: '' | InventoryFilter;
  sort: string;
  /** A fixed ISO start so cursors stay valid while the person pages. */
  since: string;
}

export const EMPTY_QUERY: ProgressQuery = {
  query: '',
  scope: '',
  state: '',
  settings: '',
  channel: '',
  governance: '',
  runner: '',
  findings: '',
  inventory: '',
  sort: 'device',
  since: '',
};

export const PROGRESS_PATH = '/agents/discovery-progress';

export function progressParams(
  q: ProgressQuery,
  extra: Record<string, string> = {}
): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(q))
    if (value && !(key === 'sort' && value === 'device'))
      params.set(key, String(value));
  for (const [key, value] of Object.entries(extra)) params.set(key, value);
  return params.toString();
}

export type DeviceRow = ProgressRow & { id: string };

/** Page and count bound to the same filters; totals never follow loaded rows. */
export function progressSource(
  q: ProgressQuery,
  onCounts: (counts: ProgressCounts) => void,
  /** The account's own count, when no filter narrows this list. */
  account?: (signal: AbortSignal) => Promise<ProgressCounts>
): CursorSource<DeviceRow> {
  return {
    async page(cursor, limit, signal) {
      const extra: Record<string, string> = { limit: String(limit) };
      if (cursor) extra.cursor = cursor;
      const page = await request<{
        items: ProgressRow[];
        next_cursor: string | null;
      }>(`${PROGRESS_PATH}?${progressParams(q, extra)}`, { signal });
      return {
        items: page.items.map((row) => ({ ...row, id: row.fingerprint })),
        nextCursor: page.next_cursor,
      };
    },
    async count(signal): Promise<ConsoleCount> {
      const filtered = await (account
        ? account(signal)
        : request<ProgressCounts>(
            `${PROGRESS_PATH}?${progressParams(q, { count: 'true' })}`,
            { signal }
          ));
      onCounts(filtered);
      return { matched: filtered.total, total: filtered.total };
    },
  };
}

/** The account line: one unfiltered count in the same window. */
export function readCounts(
  since: string,
  signal?: AbortSignal
): Promise<ProgressCounts> {
  return request<ProgressCounts>(
    `${PROGRESS_PATH}?${progressParams({ ...EMPTY_QUERY, since }, { count: 'true' })}`,
    { signal }
  );
}

export function deviceSummaryPath(fingerprint: string): string {
  return `/agents/discovery-devices/${encodeURIComponent(fingerprint)}/summary`;
}

export const CHANNEL_LABEL: Record<Channel, string> = {
  organization: 'Claude organization',
  cli: 'CLI',
  managed_settings: 'Managed settings',
  mdm: 'MDM',
  unknown: 'Unknown source',
};

/** Chip words and tone. Only a fresh complete authenticated report is Covered. */
export const COVERAGE_LABEL: Record<
  CoverageState,
  [string, 'success' | 'warning' | 'neutral']
> = {
  current: ['Covered', 'success'],
  partial: ['Incomplete', 'warning'],
  failed: ['Scan failed', 'warning'],
  unsupported: ['Unsupported', 'neutral'],
  opted_out: ['Opted out', 'neutral'],
  missing: ['Missing', 'warning'],
  stale: ['Stale', 'warning'],
  unverified: ['Unverified', 'warning'],
};

export const SETTINGS_LABEL: Record<SettingsState, string> = {
  current: 'Settings current',
  locked: 'Settings locked',
  failed: 'Write failed',
  removed: 'Settings removed',
  manual: 'Reported manually',
  missing: 'No settings receipt',
  stale: 'Older settings',
  unverified: 'Settings unverified',
};

/** Filter words; the same states the classic device list offered. */
export const RUNNER_LABEL: Record<RunnerFilter, string> = {
  online: 'Runner online',
  busy: 'Runner busy',
  idle: 'Runner idle',
  asleep: 'Runner asleep',
  offline: 'Runner offline',
  never: 'No runner',
  with_offline: 'With an offline runner',
};

export const ROSTER_SOURCE_LABEL: Record<string, string> = {
  roster_import: 'a roster import',
  organization_devices: 'Claude organization devices',
  pasted_list: 'a pasted list',
};

/** The page names a machine by label, else by the start of its fingerprint. */
export function deviceTitle(row: {
  label: string | null;
  fingerprint: string;
}): string {
  return row.label || 'Device ' + row.fingerprint.slice(0, 8);
}

export function maskFingerprint(fingerprint: string): string {
  return fingerprint.slice(0, 8) + '…' + fingerprint.slice(-4);
}

/** "Last 24 hours", "Last 7 days": the window the server applied. */
export function windowLabel(start: string, end: string): string {
  const hours = Math.round((Date.parse(end) - Date.parse(start)) / 3_600_000);
  if (!Number.isFinite(hours) || hours <= 0) return 'Current window';
  if (hours <= 25) return 'Last 24 hours';
  const days = Math.round(hours / 24);
  return `Last ${days} day${days === 1 ? '' : 's'}`;
}

/** Next step words for a gap; null when nothing is outstanding. */
export function nextAction(row: ProgressRow): string | null {
  if (row.state === 'missing')
    return 'Ask the owner to finish setup and send a first report.';
  if (row.settings === 'locked')
    return 'The settings file is locked. Deliver settings through managed settings or MDM.';
  if (row.settings === 'failed')
    return 'Check the failed write on this machine.';
  if (row.state === 'stale')
    return 'Ask the owner to bring the machine online and report again.';
  if (row.state === 'partial')
    return 'The last scan was partial. A complete report is needed to prove removal.';
  if (row.state === 'unverified')
    return 'Reports from this machine are not authenticated yet.';
  if (row.settings === 'manual')
    return 'An administrator reported these settings. Wait for the device to report.';
  if (row.settings === 'stale' || row.settings === 'removed')
    return 'Fetch current settings and report the revision again.';
  return null;
}

/** Rows that carry an owner follow-up reason on the evidence read. */
export function hasGap(row: ProgressRow): boolean {
  return (
    row.state === 'missing' ||
    ['failed', 'locked', 'stale', 'removed'].includes(row.settings)
  );
}

/**
 * Cached reads that Devices and the device page build from discovery
 * progress. Drop them after onboarding, a decision, a delivery or a roster
 * change so the next visit refreshes instead of showing an older comparison.
 */
export const DEVICE_COVERAGE_RESOURCES = [
  'devices.progress',
  'devices.progress.count',
  'devices.account',
  'device.summary',
] as const;

export type SetupSource = 'cli' | 'organization' | 'mdm';
export type SetupDestination =
  'unknown' | 'read_only' | 'locked' | 'writable' | 'manual';

/** Safe discovery setup metadata. Creates nothing and never carries a key. */
export interface DiscoverySetup {
  source: SetupSource;
  destination: SetupDestination;
  inventory: boolean;
  automatic_reporting: Record<string, unknown>;
  manual_fallback: boolean;
  managed_handoff: boolean;
  changes_routing: false;
  changes_telemetry: false;
  collect_content: false;
  can_report: boolean;
  issues_key: false;
  command?: string;
  handoff?: 'device_management';
  connections?: string;
  organization?: {
    id: string;
    enabled: boolean;
    discovery_enabled: boolean;
    max_devices: number | null;
    bootstrap_mode: string | null;
    allow_device_opt_out: boolean;
    decision_max_age_seconds: number | null;
    hook_fail_mode: string | null;
    block_sections: string[] | null;
    telemetry_tool_details: boolean;
  };
}

export function readDiscoverySetup(
  source: SetupSource,
  destination: SetupDestination,
  connection: string,
  signal?: AbortSignal
): Promise<DiscoverySetup> {
  const q = new URLSearchParams({ source, destination });
  if (source === 'organization' && connection)
    q.set('connection_id', connection);
  return request<DiscoverySetup>(`/agents/discovery-setup?${q}`, {
    signal,
    cache: 'no-store',
  });
}

/** A pending application setup. `preview` binds the issue to this exact read. */
export interface PendingSetup {
  agent_id: string;
  enrollment_id: string;
  agent_kind: string;
  expires_at: string;
  destination: SetupDestination;
  can_issue: boolean;
  next_action: 'manual' | 'managed_settings' | 'check_destination' | 'review';
  credential_id: string | null;
  scopes: string[];
  tool_set_id: string | null;
  instructions: string;
  status: string;
  preview: string;
}

/** Returned once by issue or replace. Kept in memory only, never cached. */
export interface IssuedKey {
  credential_id: string;
  token?: string;
}

function setupPath(agent: string, enrollment: string): string {
  return `/agents/${encodeURIComponent(agent)}/enrollments/${encodeURIComponent(enrollment)}/setup`;
}

export function readPendingSetup(
  agent: string,
  enrollment: string,
  destination: SetupDestination,
  signal?: AbortSignal
): Promise<PendingSetup> {
  return request<PendingSetup>(
    `${setupPath(agent, enrollment)}?destination=${destination}`,
    { signal, cache: 'no-store' }
  );
}

export function changePendingKey(
  setup: PendingSetup,
  action: 'issue' | 'replace' | 'cancel'
): Promise<IssuedKey> {
  return request<IssuedKey>(setupPath(setup.agent_id, setup.enrollment_id), {
    method: 'POST',
    cache: 'no-store',
    body: JSON.stringify({
      action,
      destination: setup.destination,
      preview: setup.preview,
      credential_id: action === 'issue' ? null : setup.credential_id,
    }),
  });
}

/** The saved decision bound to one reviewed installation and request. */
export interface DecisionReceipt {
  id: string;
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
  revision: number;
  decision: string;
  at: string;
  version: string | null;
  content_scope: string | null;
  content_hash: string | null;
  href: string;
}

/** Null means the receipt is still waiting; 404 means outside this scope. */
export async function readDecisionReceipt(
  installation: string,
  key: string,
  since: string,
  signal?: AbortSignal
): Promise<DecisionReceipt | null> {
  const extra: Record<string, string> = {
    count: 'true',
    installation_id: installation,
    decision_key: key,
  };
  const counts = await request<{ decision_receipt?: DecisionReceipt | null }>(
    `${PROGRESS_PATH}?${progressParams({ ...EMPTY_QUERY, since }, extra)}`,
    { signal, cache: 'no-store' }
  );
  return counts.decision_receipt ?? null;
}
