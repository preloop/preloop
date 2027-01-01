/**
 * Data for Settings > Compliance.
 *
 * The account-wide counts and the decision history are core routes. The team
 * register (people, devices, open findings) is assembled from the device
 * fleet routes, which exist only where the fleet capability is reported; the
 * page never calls them otherwise.
 */
import { REST_API_PREFIX } from './api-path';
import { fetchWithAuth } from './api';
import {
  deviceLabel,
  extensionFindingHref,
  type DeviceFleetDevice,
  type DeviceFleetPage,
  type FleetFinding,
} from './device-fleet-api';

export interface ExtensionStateCounts {
  approved: number;
  unapproved: number;
  unknown: number;
  total: number;
  /** Identities per Compliance tab; absent on older servers. */
  verdicts?: Partial<
    Record<'needs_decision' | 'not_allowed' | 'approved', number>
  > | null;
  /** Present identities approved before Approve pinned content. */
  legacy_any_version?: number;
}

export interface ExtensionDecisionEvent {
  id: string;
  created_at: string;
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
  action: 'state_changed' | 'pin_added' | 'pin_removed';
  previous_state: string | null;
  new_state: string | null;
  content_hash: string | null;
  note: string | null;
  decided_by_user_id: string | null;
  decided_by: string | null;
  /** Scope of an approval after a state change; absent on older servers. */
  content_scope?: 'exact' | 'any' | null;
}

async function agentsGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/agents${path}`, {
    signal,
  });
  if (!response.ok)
    throw new Error(
      response.status === 403
        ? 'You do not have permission to view agent extensions.'
        : 'Compliance data could not be loaded. Retry to refresh it.'
    );
  return response.json();
}

export const getExtensionStateCounts = (
  signal?: AbortSignal
): Promise<ExtensionStateCounts> =>
  agentsGet('/discovery-extensions/state-counts', signal);

export async function getExtensionDecisions(
  limit = 20,
  signal?: AbortSignal,
  key?: { agent_kind: string; extension_kind: string; extension_id: string }
): Promise<ExtensionDecisionEvent[]> {
  const params = new URLSearchParams({ limit: String(limit) });
  if (key) {
    params.set('agent_kind', key.agent_kind);
    params.set('extension_kind', key.extension_kind);
    params.set('extension_id', key.extension_id);
  }
  return (
    await agentsGet<{ items: ExtensionDecisionEvent[] }>(
      `/extension-decisions?${params}`,
      signal
    )
  ).items;
}

/** One person (or Unassigned) on one device with what is out of policy. */
export interface ComplianceRow {
  person: string;
  personIds: string[];
  deviceKey: string;
  device: string;
  agentKinds: string[];
  extensions: string[];
  reasons: string[];
  since: string;
  lastReport: string | null;
  decideHref: string;
  findingIds: string[];
  /** The extension behind each unapproved-extension finding, for inline decisions. */
  extensionFindings: ExtensionFindingRef[];
}

/** One extension a finding names, with what the evaluator said about it. */
export interface ExtensionFindingRef {
  agent_kind: string;
  extension_kind:
    'plugin' | 'skill' | 'hook' | 'command' | 'mcp_server' | 'subagent';
  extension_id: string;
  reason: string;
  approval_state: string;
  content_hash: string | null;
}

const EXTENSION_KINDS = new Set([
  'plugin',
  'skill',
  'hook',
  'command',
  'mcp_server',
  'subagent',
]);

/** The decision key a finding names, or null when its evidence is incomplete. */
export function extensionFindingRef(
  finding: FleetFinding
): ExtensionFindingRef | null {
  if (finding.rule !== 'unapproved_extension') return null;
  const agent = text(finding.evidence?.agent_kind);
  const kind = text(finding.evidence?.kind);
  const id = text(finding.evidence?.extension_id);
  if (!agent || !id || !EXTENSION_KINDS.has(kind)) return null;
  const hash = text(finding.evidence?.content_hash);
  return {
    agent_kind: agent,
    extension_kind: kind as ExtensionFindingRef['extension_kind'],
    extension_id: id,
    reason: findingReason(finding),
    approval_state: text(finding.evidence?.approval_state) || 'unknown',
    content_hash:
      hash && text(finding.evidence?.content_hash_status) !== 'unreadable'
        ? hash
        : null,
  };
}

export interface ComplianceSummary {
  devicesReporting: number;
  devicesStale: number;
  devicesNeverReported: number;
  agentsOnboarded: number;
  agentsNotOnboarded: number;
  openFindings: number;
  findingsByReason: Record<string, number>;
}

export interface ComplianceRegister {
  summary: ComplianceSummary;
  rows: ComplianceRow[];
  /** The fleet page held only the first devices; counts cover those shown. */
  truncated: boolean;
  devicesShown: number;
  devicesTotal: number;
}

/** Filter value for rows whose findings name no device. */
export const NO_DEVICE = '__no_device__';

export const UNASSIGNED = 'Unassigned';

const text = (value: unknown): string =>
  typeof value === 'string' ? value.trim() : '';

/** The reason a finding is out of policy: the evaluator's verdict, else its rule. */
export function findingReason(finding: FleetFinding): string {
  if (finding.rule === 'unapproved_extension')
    return text(finding.evidence?.reason) || 'unapproved';
  return finding.rule;
}

export function reasonLabel(reason: string): string {
  const spaced = reason.replace(/_/g, ' ');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function agentLabel(kind: string): string {
  const known: Record<string, string> = {
    claude_code: 'Claude Code',
    codex: 'Codex',
    codex_cli: 'Codex CLI',
    cursor: 'Cursor',
    gemini_cli: 'Gemini CLI',
    copilot: 'Copilot',
    opencode: 'OpenCode',
    deepseek: 'DeepSeek',
    devin_cli: 'Devin CLI',
    claude_desktop: 'Claude Desktop',
    vscode_copilot: 'VS Code Copilot',
  };
  return known[kind] ?? reasonLabel(kind);
}

function personOf(device: DeviceFleetDevice | undefined): {
  label: string;
  ids: string[];
} {
  const users = device?.users ?? [];
  const labels = [...new Set(users.map((u) => u.label).filter(Boolean))];
  if (labels.length === 0) return { label: UNASSIGNED, ids: [] };
  return {
    label: labels.join(', '),
    ids: [
      ...new Set(users.map((u) => u.id).filter((id): id is string => !!id)),
    ],
  };
}

function agentsOf(
  findings: FleetFinding[],
  device?: DeviceFleetDevice
): string[] {
  const kinds = findings
    .map((f) => text(f.evidence?.agent_kind))
    .filter(Boolean);
  if (kinds.length === 0 && device)
    kinds.push(
      ...device.agents
        .filter((a) => !a.managed_agent_id && a.status !== 'dismissed')
        .map((a) => a.kind)
    );
  return [...new Set(kinds)].sort();
}

/**
 * Join open findings to their devices: one row per device and its people,
 * oldest condition first. Findings with no device fall under "Unassigned".
 */
export function buildRegister(
  fleet: Pick<DeviceFleetPage, 'items'> &
    Partial<Pick<DeviceFleetPage, 'total' | 'truncated'>>,
  findings: FleetFinding[]
): ComplianceRegister {
  const devices = new Map(fleet.items.map((d) => [d.device_key, d]));
  const open = findings.filter((f) => f.state === 'open');
  const byReason: Record<string, number> = {};
  for (const finding of open) {
    const reason = findingReason(finding);
    byReason[reason] = (byReason[reason] ?? 0) + 1;
  }
  const groups = new Map<string, FleetFinding[]>();
  for (const finding of open) {
    const key = finding.device_key ?? '';
    groups.set(key, [...(groups.get(key) ?? []), finding]);
  }
  const rows: ComplianceRow[] = [...groups.entries()].map(([key, items]) => {
    const device = devices.get(key);
    const person = personOf(device);
    const owners = items
      .map((f) => f.user_id)
      .filter((id): id is string => !!id);
    const since = items
      .map((f) => f.opened_at)
      .sort((a, b) => Date.parse(a) - Date.parse(b))[0];
    const oldest = items.find((f) => f.opened_at === since) ?? items[0];
    const extensions = items
      .filter((f) => f.rule === 'unapproved_extension')
      .map((f) => {
        const id = text(f.evidence?.extension_id);
        const kind = text(f.evidence?.kind);
        return id && kind ? `${id} (${kind})` : id;
      })
      .filter(Boolean);
    const decide =
      items.find((f) => f.rule === 'unapproved_extension') ?? oldest;
    return {
      person: person.label,
      personIds: [...new Set([...person.ids, ...owners])],
      deviceKey: key,
      device: key
        ? deviceLabel(device ?? { hostname: null, device_key: key })
        : 'No device',
      agentKinds: agentsOf(items, device),
      extensions: [...new Set(extensions)].sort(),
      reasons: [...new Set(items.map(findingReason))].sort(),
      since,
      lastReport: device?.last_seen_at ?? null,
      decideHref:
        decide.rule === 'unapproved_extension'
          ? extensionFindingHref(decide)
          : decide.href || extensionFindingHref(decide),
      findingIds: items.map((f) => f.id),
      extensionFindings: [
        ...new Map(
          items
            .map(extensionFindingRef)
            .filter((ref): ref is ExtensionFindingRef => ref !== null)
            .map((ref) => [
              `${ref.agent_kind}/${ref.extension_kind}/${ref.extension_id}`,
              ref,
            ])
        ).values(),
      ],
    };
  });
  rows.sort((a, b) => Date.parse(a.since) - Date.parse(b.since));
  let reporting = 0;
  let stale = 0;
  let never = 0;
  let onboarded = 0;
  let notOnboarded = 0;
  for (const device of fleet.items) {
    if (device.collection_state === 'stale') stale += 1;
    else if (device.collection_state === 'none' || !device.collection_state)
      never += 1;
    else reporting += 1;
    onboarded += device.agents_onboarded ?? 0;
    notOnboarded += device.agents_not_onboarded ?? 0;
  }
  return {
    summary: {
      devicesReporting: reporting,
      devicesStale: stale,
      devicesNeverReported: never,
      agentsOnboarded: onboarded,
      agentsNotOnboarded: notOnboarded,
      openFindings: open.length,
      findingsByReason: byReason,
    },
    rows,
    truncated: fleet.truncated === true,
    devicesShown: fleet.items.length,
    devicesTotal: Math.max(fleet.total ?? 0, fleet.items.length),
  };
}

export interface ComplianceFilters {
  person?: string;
  device?: string;
  agent?: string;
  reason?: string;
}

export function filterRows(
  rows: ComplianceRow[],
  filters: ComplianceFilters
): ComplianceRow[] {
  return rows.filter(
    (row) =>
      (!filters.person || row.person === filters.person) &&
      (!filters.device ||
        row.deviceKey ===
          (filters.device === NO_DEVICE ? '' : filters.device)) &&
      (!filters.agent || row.agentKinds.includes(filters.agent)) &&
      (!filters.reason || row.reasons.includes(filters.reason))
  );
}

function csvCell(value: string): string {
  // A leading formula character is neutralised so a spreadsheet never runs it.
  const safe = /^[=+\-@\t\r]/.test(value) ? `'${value}` : value;
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
}

export const CSV_COLUMNS = [
  'person',
  'device',
  'device_key',
  'agents',
  'extensions',
  'reasons',
  'out_of_policy_since',
  'last_report',
  'finding_count',
] as const;

/** The register as CSV; the first line records when it was taken. */
export function registerCsv(rows: ComplianceRow[], asOf: Date): string {
  const lines = [
    `# Compliance register as of ${asOf.toISOString()}`,
    CSV_COLUMNS.join(','),
    ...rows.map((row) =>
      [
        row.person,
        row.device,
        row.deviceKey,
        row.agentKinds.join('; '),
        row.extensions.join('; '),
        row.reasons.join('; '),
        row.since,
        row.lastReport ?? '',
        String(row.findingIds.length),
      ]
        .map(csvCell)
        .join(',')
    ),
  ];
  return lines.join('\n') + '\n';
}

/* ------------------------------------------------------------------ */
/* Items: one row per extension or agent type, in one vocabulary.      */
/* ------------------------------------------------------------------ */

export type Verdict = 'needs_decision' | 'approved' | 'not_allowed';

/** Tab order and the words the page uses for each verdict. */
export const VERDICTS: { key: Verdict; label: string; empty: string }[] = [
  {
    key: 'needs_decision',
    label: 'Unreviewed or unverified',
    empty: 'No unreviewed, changed or unverified items.',
  },
  {
    key: 'not_allowed',
    label: 'Not allowed, still in use',
    empty: 'Nothing you marked not allowed is reported in use.',
  },
  {
    key: 'approved',
    label: 'Approved',
    empty: 'Nothing is approved yet.',
  },
];

const ITEM_REASONS: Record<string, string> = {
  unknown: 'Nobody decided',
  undecided: 'Nobody decided',
  content_changed: 'Changed since approval',
  content_unverified: 'Content could not be checked',
  version_unknown: 'Version not reported',
  unapproved: 'Marked not allowed',
  not_allowed: 'Marked not allowed',
  below_minimum: 'Older than the minimum version',
  blocked_version: 'Blocked version',
  approved: 'Approved',
  any_version: 'Any version',
  legacy_any_version: 'Approved (any version, from before pinning)',
};

export function itemReasonLabel(reason: string): string {
  return ITEM_REASONS[reason] ?? reasonLabel(reason);
}

const EXTENSION_KIND_LABELS: Record<string, string> = {
  plugin: 'Plugin',
  skill: 'Skill',
  hook: 'Hook',
  command: 'Command',
  mcp_server: 'MCP server',
  subagent: 'Subagent',
};

export function extensionKindLabel(kind: string): string {
  return EXTENSION_KIND_LABELS[kind] ?? reasonLabel(kind);
}

/** The verdict an extension's effective state maps to. */
export function extensionVerdict(state: string | undefined): Verdict {
  if (state === 'approved') return 'approved';
  if (state === 'unapproved') return 'not_allowed';
  return 'needs_decision';
}

/** Effective extension states that make up each verdict's tab. */
export const EXTENSION_STATES: Record<Verdict, string[]> = {
  needs_decision: ['unknown', 'content_changed', 'content_unverified'],
  not_allowed: ['unapproved'],
  approved: ['approved'],
};

export interface ExtensionAggregateLike {
  agent_kind: string;
  extension_kind: string;
  extension_id: string;
  approval_state: string;
  effective_state?: string;
  /** How an approval treats content; absent on older servers. */
  approval_mode?: string | null;
  device_count: number;
  people_count?: number;
  versions: string[];
  first_seen_at?: string | null;
  details?: { name?: string } | null;
  device_refs?: string[];
  person_ids?: string[];
  /** Claude Code telemetry evidence (#2869); null when the account has none. */
  loaded?: { seats: number; last_loaded_at: string | null } | null;
  /** Seen only in telemetry; no device report lists it. */
  evidence_only?: boolean;
}

export interface AgentTypeLike {
  agent_kind: string;
  verdict: Verdict;
  device_count: number;
  not_onboarded_count: number;
  versions: { version: string | null; verdict: Verdict; reason: string }[];
  first_seen_at: string | null;
  decision: { approval_state: string } | null;
  devices?: { device: string }[];
}

export interface ComplianceItem {
  key: string;
  type: 'extension' | 'agent';
  name: string;
  /** Secondary line: what it is and which agent it belongs to. */
  context: string;
  agentKind: string;
  kind: string;
  verdict: Verdict;
  reason: string;
  devices: number;
  people: number | null;
  versions: string[];
  firstSeen: string | null;
  /** Device fingerprints (a sample for extensions) to name inline. */
  deviceRefs: string[];
  /** Users (a sample) to name inline; agent rows derive them from devices. */
  personIds: string[];
  extension?: ExtensionAggregateLike;
  agent?: AgentTypeLike;
  /** Telemetry load evidence; undefined for agents, null without telemetry. */
  loaded?: ExtensionAggregateLike['loaded'];
  /** Listed only because Claude Code telemetry reported it. */
  evidenceOnly?: boolean;
}

export function extensionItem(row: ExtensionAggregateLike): ComplianceItem {
  const state = row.effective_state ?? row.approval_state;
  // An approval that accepts any content says so wherever it is shown.
  const mode =
    state === 'approved' &&
    (row.approval_mode === 'any_version' ||
      row.approval_mode === 'legacy_any_version')
      ? row.approval_mode
      : null;
  return {
    key: `ext:${row.agent_kind}/${row.extension_kind}/${row.extension_id}`,
    type: 'extension',
    // Claude Code withholds names without tool details; the server stores
    // those loads under the id "redacted".
    name:
      row.evidence_only && row.extension_id === 'redacted'
        ? 'Name withheld'
        : row.details?.name || row.extension_id,
    context: `${extensionKindLabel(row.extension_kind)} · ${agentLabel(row.agent_kind)}`,
    agentKind: row.agent_kind,
    kind: row.extension_kind,
    verdict: extensionVerdict(state),
    reason: mode ?? state,
    devices: row.device_count,
    people: row.people_count ?? null,
    versions: row.versions ?? [],
    firstSeen: row.first_seen_at ?? null,
    deviceRefs: row.device_refs ?? [],
    personIds: row.person_ids ?? [],
    extension: row,
    loaded: row.loaded ?? null,
    evidenceOnly: !!row.evidence_only,
  };
}

/** One row for an agent type, in the tab of its verdict. */
export function agentItem(row: AgentTypeLike): ComplianceItem {
  const worst =
    row.versions.find((v) => v.verdict === row.verdict)?.reason ??
    (row.verdict === 'approved'
      ? 'approved'
      : row.verdict === 'not_allowed'
        ? 'not_allowed'
        : 'undecided');
  const onboarding = row.not_onboarded_count
    ? ` · ${row.not_onboarded_count} not onboarded`
    : '';
  return {
    key: `agent:${row.agent_kind}`,
    type: 'agent',
    name: agentLabel(row.agent_kind),
    context: `Agent type${onboarding}`,
    agentKind: row.agent_kind,
    kind: 'agent',
    verdict: row.verdict,
    reason: worst,
    devices: row.device_count,
    people: null,
    versions: row.versions
      .map((v) => v.version)
      .filter((v): v is string => !!v),
    firstSeen: row.first_seen_at,
    deviceRefs: (row.devices ?? []).map((d) => d.device),
    personIds: [],
    agent: row,
  };
}

export interface ItemFilters {
  q?: string;
  type?: 'extension' | 'agent';
  agent?: string;
  kind?: string;
  /** Only approvals from before Approve pinned content. */
  legacy?: boolean;
}

export function filterItems(
  items: ComplianceItem[],
  filters: ItemFilters
): ComplianceItem[] {
  const q = filters.q?.trim().toLowerCase();
  return items.filter(
    (item) =>
      (!filters.type || item.type === filters.type) &&
      (!filters.agent || item.agentKind === filters.agent) &&
      (!filters.kind || item.kind === filters.kind) &&
      (!q ||
        item.name.toLowerCase().includes(q) ||
        item.key.toLowerCase().includes(q))
  );
}

export type ItemSort = 'devices' | 'people' | 'name' | 'agent' | 'first_seen';

export const SORT_LABELS: Record<ItemSort, string> = {
  devices: 'Most devices',
  people: 'Most people',
  name: 'Name',
  agent: 'Agent',
  first_seen: 'Newest first',
};

/**
 * Agents to offer in the filter: every agent on a loaded row, every agent
 * type in the inventory, and the current choice, so the list is never empty
 * while rows exist and never loses the selected value.
 */
export function agentOptions(
  items: Pick<ComplianceItem, 'agentKind'>[],
  inventoryKinds: string[],
  current?: string
): [string, string][] {
  const kinds = new Set<string>([
    ...items.map((i) => i.agentKind),
    ...inventoryKinds,
    ...(current ? [current] : []),
  ]);
  kinds.delete('');
  return [...kinds]
    .map((k): [string, string] => [k, agentLabel(k)])
    .sort((a, b) => a[1].localeCompare(b[1]));
}

export function sortItems(
  items: ComplianceItem[],
  sort: ItemSort
): ComplianceItem[] {
  const byName = (a: ComplianceItem, b: ComplianceItem) =>
    a.name.localeCompare(b.name) || a.key.localeCompare(b.key);
  const compare: Record<
    ItemSort,
    (a: ComplianceItem, b: ComplianceItem) => number
  > = {
    devices: (a, b) => b.devices - a.devices || byName(a, b),
    people: (a, b) => (b.people ?? -1) - (a.people ?? -1) || byName(a, b),
    name: byName,
    agent: (a, b) =>
      agentLabel(a.agentKind).localeCompare(agentLabel(b.agentKind)) ||
      byName(a, b),
    first_seen: (a, b) =>
      (Date.parse(b.firstSeen ?? '') || 0) -
        (Date.parse(a.firstSeen ?? '') || 0) || byName(a, b),
  };
  return [...items].sort(compare[sort]);
}

export const ITEM_CSV_COLUMNS = [
  'status',
  'reason',
  'type',
  'name',
  'identifier',
  'kind',
  'agent',
  'devices',
  'people',
  'versions',
  'first_seen',
  'device_names',
  'people_names',
  'enrolled_agents',
] as const;

/**
 * The CSV's "# Partial:" note: missing row pages, or a device directory that
 * failed or was cut short, which leaves name columns showing short ids.
 */
export function exportPartialNote(
  rows: number,
  pages: 'complete' | 'failed' | 'more',
  directory: 'complete' | 'failed' | 'truncated'
): string | undefined {
  const notes = [
    pages === 'failed'
      ? `${rows} rows; a page failed to load, so more rows exist`
      : pages === 'more'
        ? `${rows} rows; more rows exist that were not read`
        : '',
    directory === 'failed'
      ? 'device names did not load; name columns show short device ids'
      : directory === 'truncated'
        ? 'only some devices are named; others show short device ids'
        : '',
  ].filter(Boolean);
  return notes.length ? notes.join('; ') : undefined;
}

/** Names for one CSV row, from the device directory the page holds. */
export interface ItemNames {
  devices: string[];
  people: string[];
  /** Enrolled agents of the row's agent kind, as "Name (role)". */
  agents: string[];
}

/** Names joined for a cell, with the remainder counted when names run out. */
function namesCell(names: string[], total: number | null): string {
  const more =
    total !== null && total > names.length ? total - names.length : 0;
  return [...names, ...(more ? [`${more} more`] : [])].join('; ');
}

/** The inventory as CSV, one row per item; the first line records when. */
export function itemsCsv(
  items: ComplianceItem[],
  asOf: Date,
  partial?: string,
  names?: (item: ComplianceItem) => ItemNames
): string {
  const label = Object.fromEntries(VERDICTS.map((v) => [v.key, v.label]));
  const lines = [
    `# Compliance inventory as of ${asOf.toISOString()}`,
    ...(partial ? [`# Partial: ${partial}`] : []),
    ITEM_CSV_COLUMNS.join(','),
    ...items.map((item) => {
      const named = names?.(item) ?? { devices: [], people: [], agents: [] };
      return [
        label[item.verdict],
        itemReasonLabel(item.reason),
        item.type === 'agent' ? 'agent type' : 'extension',
        item.name,
        item.extension?.extension_id ?? item.agentKind,
        item.type === 'agent' ? '' : extensionKindLabel(item.kind),
        agentLabel(item.agentKind),
        String(item.devices),
        item.people === null ? '' : String(item.people),
        item.versions.join('; '),
        item.firstSeen ?? '',
        namesCell(named.devices, item.devices),
        namesCell(named.people, item.people),
        named.agents.join('; '),
      ]
        .map(csvCell)
        .join(',');
    }),
  ];
  return lines.join('\n') + '\n';
}

/** A decision on an extension or an agent type, for one history list. */
export interface DecisionRow {
  id: string;
  at: string;
  who: string;
  subject: string;
  context: string;
  change: string;
  note: string | null;
}

const STATE_WORDS: Record<string, string> = {
  approved: 'Approved',
  unapproved: 'Not allowed',
  unknown: 'Undecided',
};

const stateWord = (state: string | null): string =>
  state ? (STATE_WORDS[state] ?? reasonLabel(state)) : '';

export function extensionDecisionRow(
  event: ExtensionDecisionEvent
): DecisionRow {
  const change =
    event.action === 'pin_added'
      ? 'Approved one content version'
      : event.action === 'pin_removed'
        ? 'Removed an approved content version'
        : event.previous_state
          ? `${stateWord(event.previous_state)} → ${stateWord(event.new_state)}`
          : `Set to ${stateWord(event.new_state)}`;
  const scope =
    event.action === 'state_changed' && event.new_state === 'approved'
      ? event.content_scope === 'any'
        ? ' (any version)'
        : event.content_scope === 'exact'
          ? ' (this content)'
          : ''
      : '';
  return {
    id: `ext-${event.id}`,
    at: event.created_at,
    who: event.decided_by ?? 'Removed user',
    subject: event.extension_id,
    context: `${extensionKindLabel(event.extension_kind)} · ${agentLabel(event.agent_kind)}`,
    change: change + scope,
    note: event.note,
  };
}

export function agentDecisionRow(event: {
  exact_version?: string | null;
  id: string;
  created_at: string;
  agent_kind: string;
  previous_state: string | null;
  new_state: string;
  min_version: string | null;
  blocked_versions: string[];
  note: string | null;
  decided_by: string | null;
}): DecisionRow {
  const rules = [
    event.exact_version ? `pinned to ${event.exact_version}` : '',
    event.min_version ? `minimum ${event.min_version}` : '',
    event.blocked_versions.length
      ? `blocked ${event.blocked_versions.join(', ')}`
      : '',
  ]
    .filter(Boolean)
    .join(', ');
  const base = event.previous_state
    ? `${stateWord(event.previous_state)} → ${stateWord(event.new_state)}`
    : `Set to ${stateWord(event.new_state)}`;
  return {
    id: `agent-${event.id}`,
    at: event.created_at,
    who: event.decided_by ?? 'Removed user',
    subject: agentLabel(event.agent_kind),
    context: 'Agent type',
    change: rules ? `${base} (${rules})` : base,
    note: event.note,
  };
}

export function mergeDecisions(rows: DecisionRow[]): DecisionRow[] {
  return [...rows].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

export function decisionsCsv(rows: DecisionRow[], asOf: Date): string {
  return (
    [
      `# Compliance decisions as of ${asOf.toISOString()}`,
      'when,who,subject,context,change,note',
      ...rows.map((r) =>
        [r.at, r.who, r.subject, r.context, r.change, r.note ?? '']
          .map(csvCell)
          .join(',')
      ),
    ].join('\n') + '\n'
  );
}
