import { consoleHref } from './console-route-aliases';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';
import { DEVICE_COVERAGE_RESOURCES } from './discovery-progress-api';
import { fetchWithAuth, getFeatures, getUserProfile } from './api';
import type { UserProfile } from './api';

export function hasFleetPermission(
  user: Pick<UserProfile, 'permissions' | 'is_account_owner'>,
  permission: string
): boolean {
  return Array.isArray(user.permissions)
    ? user.permissions.includes(permission)
    : user.is_account_owner === true;
}

export interface FleetAgent {
  id: string;
  kind: string;
  status: string;
  managed_agent_id: string | null;
  lifecycle_state?: string | null;
  owner_user_id?: string | null;
  name?: string | null;
  version?: string | null;
  /** candidate ids are discovery-candidate ids; inventory ids are synthetic. */
  source?: 'candidate' | 'inventory' | 'managed_agent';
  first_seen_at: string | null;
  last_seen_at: string | null;
}
interface ClaudePolicyObservation {
  agent_kind?: string;
  claude_org_policy?: {
    fetched: boolean;
    cached_keys: string[];
    managed_keys?: string[];
    blocks: string[];
    incomplete?: boolean;
  };
}

/** Summarize each Claude profile in this observer's device report. */
export function claudePolicyStatus(source: Record<string, unknown>): string[] {
  const evidence = source.evidence as
    { applications?: ClaudePolicyObservation[] } | undefined;
  if (!Array.isArray(evidence?.applications)) return [];
  const capabilities: Record<string, string> = {
    allowManagedHooksOnly: 'approval hooks',
    disableAllHooks: 'all hooks',
    'strictPluginOnlyCustomization.hooks': 'local approval hooks',
    'strictPluginOnlyCustomization.mcp': 'local MCP servers',
    allowManagedMcpServersOnly: 'MCP server allowlist',
    deniedMcpServers: 'MCP server denylist',
    'permissions.deny': 'MCP tools',
    strictKnownMarketplaces: 'plugin marketplace',
  };
  return evidence.applications.flatMap(
    ({ agent_kind, claude_org_policy: policy }) => {
      if (agent_kind !== 'claude_code' || !policy) return [];
      const status = [];
      if (policy.fetched) status.push('remote settings cached');
      else if (policy.cached_keys.length) status.push('remote cache inactive');
      if (policy.managed_keys?.length)
        status.push('device-managed settings present');
      if (policy.incomplete) status.push('inspection incomplete');
      if (policy.blocks.length)
        status.push(
          'blocked: ' + policy.blocks.map((key) => capabilities[key]).join(', ')
        );
      if (!status.length) status.push('no managed settings found');
      return ['Claude organization policy · ' + status.join(' · ')];
    }
  );
}

export interface DeviceFleetDevice {
  device_key: string;
  hostname: string | null;
  os: string | null;
  runner_state: string;
  collection_state: string;
  inventory_state: string;
  roster_state: string;
  verification: 'unverified';
  last_seen_at: string | null;
  agents_onboarded: number;
  agents_not_onboarded: number;
  /** Roster entries may have no account user, so no id to link. */
  users: {
    id: string | null;
    label: string;
    source?: 'runner_registrant' | 'agent_owner' | 'roster';
  }[];
  runners: {
    id: string;
    name: string;
    state: string;
    hostname?: string | null;
    last_heartbeat?: string | null;
  }[];
  agents: FleetAgent[];
  sources: Record<string, unknown>[];
  possible_same_machine_as: string[];
  findings: FleetFinding[];
}
export interface DeviceFleetPage {
  items: DeviceFleetDevice[];
  total: number;
  truncated: boolean;
  summary: {
    devices: number;
    with_runner_online: number;
    with_ungoverned_agents: number;
    expected_missing: number;
    has_roster: boolean;
  };
  unassigned_agents: FleetAgent[];
}
export interface FleetFinding {
  id: string;
  rule: string;
  device_key: string | null;
  user_id: string | null;
  state: string;
  opened_at: string;
  last_evaluated_at: string;
  evidence: Record<string, unknown>;
  limitation: string;
  title: string;
  detail: string;
  href: string;
}
export type FleetRuleName =
  | 'traffic_without_runner'
  | 'discovered_not_onboarded'
  | 'agent_quiet'
  | 'control_drift'
  | 'stale_inventory'
  | 'unapproved_extension';
/**
 * Rules whose thresholds are set per reporter source. Stale inventory also
 * stores per-source values; the page keeps them unchanged and edits only its
 * inventory freshness.
 */
export const EVIDENCE_RULES: readonly FleetRuleName[] = [
  'agent_quiet',
  'control_drift',
  'stale_inventory',
];
export const SOURCE_RULES: readonly FleetRuleName[] = [
  'agent_quiet',
  'control_drift',
];
export const FLEET_CHANNELS = ['attention', 'email', 'push', 'webhook'];
export interface FleetRule {
  rule: FleetRuleName;
  enabled: boolean;
  channels: string[];
  window_minutes?: number;
  grace_minutes?: number | null;
  days?: number;
  inactivity_days?: number | null;
  /** Reporter source (device credential id) to freshness in seconds. */
  source_freshness_seconds?: Record<string, number>;
  inventory_freshness_seconds?: number;
  /** Server fields this page does not edit, returned unchanged on save. */
  passthrough?: Record<string, unknown>;
}
export interface FleetDeviceCredential {
  id: string;
  binding: { workstation_fingerprint: string };
  state: 'active' | 'expired' | 'revoked';
  expires_at: string;
}
export const fleetHref = (key?: string): string =>
  consoleHref(
    '/console/settings/device-fleet' +
      (key ? `?device=${encodeURIComponent(key)}` : '')
  );

/** No fleet endpoint is contacted until capability and permission resolve. */
export async function fleetAccess(): Promise<{
  view: boolean;
  manage: boolean;
  /** Instance (platform) administrator: the map trusts account-wide realtime. */
  instanceAdmin: boolean;
  userId: string;
}> {
  const [features, user] = await Promise.all([getFeatures(), getUserProfile()]);
  const enabled = features.features.fleet_coverage === true;
  return {
    view: enabled && hasFleetPermission(user, 'view_device_fleet'),
    manage: enabled && hasFleetPermission(user, 'manage_device_fleet'),
    instanceAdmin: user?.is_superuser === true,
    userId: String(user?.id ?? ''),
  };
}
async function request<T>(
  path: string,
  signal?: AbortSignal,
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/fleet${path}`, {
    signal,
    ...(body === undefined
      ? {}
      : {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }),
  });
  if (!response.ok) {
    const validation =
      body !== undefined && response.status === 422
        ? await validationMessage(response)
        : '';
    const saving = body !== undefined;
    throw new Error(
      response.status === 403
        ? saving
          ? 'You do not have permission to change device fleet settings.'
          : 'You do not have permission to view device fleet.'
        : validation ||
            (saving
              ? 'Alert settings could not be saved. Retry, or reload if the problem continues.'
              : 'Device fleet could not be loaded. Retry to refresh it.')
    );
  }
  if (body !== undefined) forgetCoverage();
  return response.json();
}

/** A roster or settings change alters the expected and reporting comparison. */
function forgetCoverage(): void {
  currentConsoleSession()?.cache.invalidate(...DEVICE_COVERAGE_RESOURCES);
}

/**
 * The settings validators state which threshold is missing; their messages
 * name fields, never device or person identifiers, so they are shown as is.
 */
async function validationMessage(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as { detail?: unknown };
    const detail = payload.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail))
      return detail
        .map((item) =>
          String((item as { msg?: unknown })?.msg ?? '').replace(
            /^Value error, /,
            ''
          )
        )
        .filter(Boolean)
        .join(' ');
  } catch {
    // An unreadable body falls back to the generic message.
  }
  return '';
}
export const getDeviceFleet = (
  signal?: AbortSignal
): Promise<DeviceFleetPage> => request('/device-fleet', signal);
export async function getFleetDevice(
  key: string,
  signal?: AbortSignal
): Promise<DeviceFleetDevice> {
  const result = await request<{
    device: DeviceFleetDevice;
    observations: Record<string, unknown>[];
  }>(`/device-fleet/detail?device_key=${encodeURIComponent(key)}`, signal);
  return { ...result.device, sources: result.observations };
}
export const getFleetFindings = (
  signal?: AbortSignal
): Promise<{ items: FleetFinding[] }> => request('/findings', signal);
export interface FleetRoster {
  schema_version: 1;
  total: number;
  items: { id: string; device_ref_hash: string; platform: string }[];
}
export const getFleetRoster = (signal?: AbortSignal): Promise<FleetRoster> =>
  request('/roster', signal);

/** A complete replacement; the server validates every row before storing any. */
export async function replaceFleetRosterCsv(
  file: File,
  retainDisplayNames: boolean,
  signal?: AbortSignal
): Promise<FleetRoster> {
  const body = new FormData();
  body.append('file', file);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/fleet/roster/csv?retain_display_names=${retainDisplayNames}`,
    { method: 'PUT', body, signal }
  );
  if (!response.ok) {
    // Never reflect validation inputs containing device or person identifiers.
    const messages: Record<number, string> = {
      403: 'You do not have permission to replace the roster.',
      413: 'Roster CSV must be at most 1 MiB.',
      422: 'Roster was not replaced. Check CSV columns, platforms, duplicate references and the 5,000-device limit.',
    };
    throw new Error(
      messages[response.status] ||
        'Roster replacement could not be confirmed. Refresh the roster before retrying.'
    );
  }
  forgetCoverage();
  return response.json();
}

type RuleSettings = Record<string, unknown> & {
  enabled?: boolean;
  channels: Record<string, boolean>;
};
interface Settings {
  schema_version: 1;
  rules: Partial<Record<FleetRuleName, RuleSettings>>;
  unapproved_extension_enabled?: boolean;
}
const KNOWN_RULES: readonly FleetRuleName[] = [
  'traffic_without_runner',
  'discovered_not_onboarded',
  ...EVIDENCE_RULES,
  'unapproved_extension',
];
/** Fields edited on this page; everything else round-trips untouched. */
const EDITED = new Set([
  'enabled',
  'channels',
  'window_minutes',
  'grace_minutes',
  'not_onboarded_days',
  'inactivity_days',
  'source_freshness_seconds',
  'inventory_freshness_seconds',
]);
function optionalNumber(value: unknown): number | undefined {
  return typeof value === 'number' ? value : undefined;
}
function ruleFromSettings(rule: FleetRuleName, value: RuleSettings): FleetRule {
  const result: FleetRule = {
    rule,
    enabled: value.enabled === true,
    channels: Object.keys(value.channels).filter(
      (channel) => value.channels[channel]
    ),
    passthrough: Object.fromEntries(
      Object.entries(value).filter(([key]) => !EDITED.has(key))
    ),
  };
  if (!EVIDENCE_RULES.includes(rule)) {
    result.window_minutes = optionalNumber(value.window_minutes);
    result.grace_minutes = optionalNumber(value.grace_minutes);
    result.days = optionalNumber(value.not_onboarded_days);
    return result;
  }
  result.source_freshness_seconds = {
    ...((value.source_freshness_seconds as Record<string, number>) || {}),
  };
  if (rule === 'agent_quiet') {
    result.inactivity_days = optionalNumber(value.inactivity_days) ?? null;
    result.grace_minutes = optionalNumber(value.grace_minutes) ?? null;
  }
  if (rule === 'stale_inventory')
    result.inventory_freshness_seconds = optionalNumber(
      value.inventory_freshness_seconds
    );
  return result;
}
export interface FleetRuleSet {
  items: FleetRule[];
  /** Rules this build does not know, returned unchanged by the full PUT. */
  unknown: Record<string, unknown>;
}
function rulesFromSettings(settings: Settings): FleetRuleSet {
  // Rules this page does not know, or the server does not return, stay hidden.
  return {
    items: KNOWN_RULES.filter((rule) => settings.rules[rule]).map((rule) =>
      ruleFromSettings(rule, {
        ...(settings.rules[rule] as RuleSettings),
        ...(rule === 'unapproved_extension'
          ? { enabled: settings.unapproved_extension_enabled }
          : {}),
      })
    ),
    unknown: Object.fromEntries(
      Object.entries(settings.rules).filter(
        ([rule]) => !KNOWN_RULES.includes(rule as FleetRuleName)
      )
    ),
  };
}
function settingsFromRule(rule: FleetRule): Record<string, unknown> {
  const body: Record<string, unknown> = {
    ...(rule.passthrough || {}),
    ...(rule.rule === 'unapproved_extension' ? {} : { enabled: rule.enabled }),
    channels: Object.fromEntries(
      FLEET_CHANNELS.map((channel) => [
        channel,
        rule.channels.includes(channel),
      ])
    ),
  };
  if (rule.rule === 'unapproved_extension') return body;
  if (!EVIDENCE_RULES.includes(rule.rule))
    return {
      ...body,
      window_minutes: rule.window_minutes,
      grace_minutes: rule.grace_minutes,
      not_onboarded_days: rule.days,
    };
  body.source_freshness_seconds = rule.source_freshness_seconds || {};
  if (rule.rule === 'agent_quiet') {
    body.inactivity_days = rule.inactivity_days ?? null;
    body.grace_minutes = rule.grace_minutes ?? null;
  }
  if (
    rule.rule === 'stale_inventory' &&
    rule.inventory_freshness_seconds !== undefined
  )
    body.inventory_freshness_seconds = rule.inventory_freshness_seconds;
  return body;
}
/**
 * The checks the server applies to the quiet rule, run before saving so an
 * incomplete rule is never sent. Returns the server's wording, or ''.
 */
export function fleetRuleProblem(rule: FleetRule): string {
  if (rule.rule !== 'agent_quiet' || !rule.enabled) return '';
  if (!Object.keys(rule.source_freshness_seconds || {}).length)
    return 'Enabled quiet rule requires source-specific freshness thresholds';
  if (rule.inactivity_days == null || rule.grace_minutes == null)
    return 'Enabled quiet rule requires inactivity_days and grace_minutes';
  return '';
}
export async function getFleetRules(
  signal?: AbortSignal
): Promise<FleetRuleSet> {
  return rulesFromSettings(await request<Settings>('/settings', signal));
}
export async function saveFleetRules(
  items: FleetRule[],
  signal?: AbortSignal,
  unknown: Record<string, unknown> = {}
): Promise<FleetRuleSet> {
  const rules = {
    ...unknown,
    ...Object.fromEntries(
      items.map((rule) => [rule.rule, settingsFromRule(rule)])
    ),
  };
  const extension = items.find((rule) => rule.rule === 'unapproved_extension');
  return rulesFromSettings(
    await request<Settings>('/settings', signal, {
      schema_version: 1,
      rules,
      ...(extension ? { unapproved_extension_enabled: extension.enabled } : {}),
    })
  );
}
/** Device credentials are the reporter sources a freshness threshold names. */
export async function getFleetDeviceCredentials(
  signal?: AbortSignal
): Promise<FleetDeviceCredential[]> {
  const result = await request<{ items?: FleetDeviceCredential[] }>(
    '/devices',
    signal
  );
  return Array.isArray(result.items) ? result.items : [];
}
export const inventoryLimitation =
  'Inventory shows files found on disk. It cannot confirm that the agent loaded or ran them.';

export function extensionFindingHref(finding: FleetFinding): string {
  return finding.device_key
    ? `${fleetHref(finding.device_key)}&finding=${encodeURIComponent(finding.id)}`
    : fleetHref();
}

export function extensionFindingLocation(
  finding: FleetFinding,
  device?: DeviceFleetDevice
): string {
  const reported = finding.evidence.device_name;
  const host = device
    ? deviceLabel(device)
    : typeof reported === 'string' && reported !== finding.device_key
      ? reported
      : finding.device_key
        ? deviceLabel({ hostname: null, device_key: finding.device_key })
        : '';
  const labels =
    device?.users.map((u) => u.label) ?? finding.evidence.device_people;
  const people = Array.isArray(labels)
    ? [...new Set(labels.filter((v) => typeof v === 'string' && v))].join(', ')
    : '';
  return [host && `On ${host}`, people && `Associated with ${people}`]
    .filter(Boolean)
    .join(' · ');
}

/** Name the installed extension and the evaluator's reason when available. */
export function fleetFindingTitle(
  finding: Pick<FleetFinding, 'rule' | 'evidence' | 'title'>
): string {
  if (finding.rule === 'unapproved_extension') {
    const text = (value: unknown): string =>
      typeof value === 'string' ? value.trim() : '';
    const name = text(finding.evidence?.extension_id);
    const kind = text(finding.evidence?.kind);
    const reason = text(finding.evidence?.reason).replace(/_/g, ' ');
    const identity = name && kind ? `${name} (${kind})` : name || kind;
    if (
      name &&
      kind &&
      finding.title?.startsWith(`${name} (${kind.replace(/_/g, ' ')}) `)
    )
      return finding.title;
    const title = [
      identity,
      reason ? reason.charAt(0).toUpperCase() + reason.slice(1) : '',
    ]
      .filter(Boolean)
      .join(': ');
    return (
      title || finding.title || 'An installed agent extension needs approval.'
    );
  }
  if (finding.title) return finding.title;
  return finding.rule === 'traffic_without_runner'
    ? 'Agent traffic continued while no runner of this user was online.'
    : 'Discovered agents have not been onboarded.';
}

/**
 * One chip recipe for a runner's state wherever a device is named: live
 * states are success, everything else is a neutral state, never an alarm.
 */
export function runnerStateChip(state: string): {
  label: string;
  variant: 'success' | 'neutral';
} {
  const live = state === 'online' || state === 'busy' || state === 'idle';
  const label =
    state === 'never'
      ? 'No runner'
      : `Runner ${state === 'online' ? 'online' : state}`;
  return { label, variant: live ? 'success' : 'neutral' };
}

/** A device's display name: the hostname, else a shortened key. */
export function deviceLabel(device: {
  hostname: string | null;
  device_key: string;
}): string {
  if (device.hostname) return device.hostname;
  const [kind, value = ''] = device.device_key.split(':', 2);
  return kind === 'runner'
    ? `Runner ${value.slice(0, 8)}`
    : `Device ${value.slice(0, 8)}`;
}

/** Platform names as people write them. */
export function osLabel(os: string | null): string {
  if (!os) return 'Unknown OS';
  const known: Record<string, string> = {
    darwin: 'macOS',
    macos: 'macOS',
    linux: 'Linux',
    windows: 'Windows',
    win32: 'Windows',
  };
  return known[os.toLowerCase()] || os;
}

/** Read the present registry without treating an old report as enrollment. */
export async function refreshFleetIdentities(
  devices: DeviceFleetDevice[],
  unassigned: FleetAgent[],
  signal?: AbortSignal
): Promise<void> {
  const agents = [...devices.flatMap((d) => d.agents), ...unassigned];
  const sources = devices.flatMap((d) => d.sources || []);
  const agentIds = [
    ...new Set(agents.map((a) => a.managed_agent_id).filter(Boolean)),
  ];
  const observerIds = [
    ...new Set(
      sources.map((s) => s.source_ref).filter((id) => typeof id === 'string')
    ),
  ];
  const identities = new Map<
    string,
    { name: string | null; lifecycle_state: string | null }
  >();
  const observers: Record<string, string> = {};
  for (
    let offset = 0;
    offset < Math.max(agentIds.length, observerIds.length);
    offset += 1000
  ) {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/fleet/identities`,
      {
        method: 'POST',
        signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          agent_ids: agentIds.slice(offset, offset + 1000),
          observer_ids: observerIds.slice(offset, offset + 1000),
        }),
      }
    );
    if (!response.ok)
      throw new Error('Current enrollment could not be loaded.');
    const data = await response.json();
    for (const agent of data.agents || []) identities.set(agent.id, agent);
    Object.assign(observers, data.observers || {});
  }
  for (const agent of agents) {
    if (!agent.managed_agent_id) continue;
    const current = identities.get(agent.managed_agent_id);
    agent.lifecycle_state = current?.lifecycle_state ?? null;
    agent.name = current?.name || agent.name;
  }
  for (const source of sources)
    source.observer_name = observers[String(source.source_ref)] || null;
}

export function enrollmentChip(agent: FleetAgent): {
  label: string;
  variant: 'success' | 'neutral';
} {
  switch (agent.lifecycle_state) {
    case 'active':
      return { label: 'Enrolled', variant: 'success' };
    case 'decommissioned':
      return { label: 'Decommissioned', variant: 'neutral' };
    case 'suspended':
      return { label: 'Paused', variant: 'neutral' };
    default:
      return { label: 'Current enrollment unknown', variant: 'neutral' };
  }
}
