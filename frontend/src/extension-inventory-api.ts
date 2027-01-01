import { fetchWithAuth, getUserProfile, onApiCachesInvalidated } from './api';
import { REST_API_PREFIX } from './api-path';
import { hasFleetPermission } from './device-fleet-api';
import { hasPermission } from './permissions';

export type ExtensionApprovalState = 'approved' | 'unapproved' | 'unknown';
/**
 * How an approved decision treats content: `pinned` runs only reviewed
 * hashes, `any_version` was chosen for a trusted source, and
 * `legacy_any_version` is a name approval from before Approve pinned content.
 */
export type ExtensionApprovalMode =
  'pinned' | 'any_version' | 'legacy_any_version';
export type ExtensionContentScope = 'exact' | 'any';

/** Words for an approval mode; pinned is the default and gets none. */
export function approvalModeLabel(
  mode: ExtensionApprovalMode | null | undefined
): string {
  if (mode === 'any_version') return 'Any version';
  if (mode === 'legacy_any_version')
    return 'Approved (any version, from before pinning)';
  return '';
}

/** Optional parts of an approve: scope, its reason, and pin handling. */
export interface ApproveOptions {
  contentScope?: ExtensionContentScope;
  note?: string | null;
  keepExistingPins?: boolean;
}

export interface ExtensionInventoryCollection {
  collect_enabled: boolean;
}

const SETTINGS_PATH = `${REST_API_PREFIX}/account/extension-inventory/settings`;

export async function getExtensionInventorySettings(): Promise<ExtensionInventoryCollection> {
  const response = await fetchWithAuth(SETTINGS_PATH);
  if (!response.ok) throw new Error('Could not load inventory settings.');
  return response.json();
}

export async function updateExtensionInventorySettings(
  enabled: boolean
): Promise<ExtensionInventoryCollection> {
  const response = await fetchWithAuth(SETTINGS_PATH, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ collect_enabled: enabled }),
  });
  if (!response.ok) throw new Error('Could not save inventory settings.');
  return response.json();
}

export async function canManageExtensionInventorySettings(): Promise<boolean> {
  const user = await getUserProfile();
  return hasPermission(user.permissions, 'manage_account');
}

/** Per-device state once content pins are applied (#2321). */
export type ExtensionEffectiveState =
  ExtensionApprovalState | 'content_changed' | 'content_unverified';
export type ContentHashStatus = 'ok' | 'too_large' | 'unreadable';
export interface ContentHashBucket {
  content_hash: string | null;
  status: ContentHashStatus;
  device_count: number;
  pinned: boolean;
  scopes?: InstalledExtension['scope'][];
}
export interface ExtensionPin {
  id: string;
  content_hash: string;
  version: string | null;
  note: string | null;
  pinned_by_user_id: string | null;
  pinned_by: string | null;
  pinned_at: string;
}
export type ExtensionSource =
  | 'official_marketplace'
  | 'third_party_marketplace'
  | 'git'
  | 'local'
  | 'builtin'
  | 'unknown';
export interface ExtensionDetails {
  skill_origin?: string;
  read_problem?: string;
  name?: string;
  description?: string;
  description_withheld?: boolean;
  invocation?: string;
  script_count?: number | null;
  plugin?: string;
  author?: string;
  bundles?: {
    skills: number;
    commands: number;
    hooks: number;
    mcp_servers: number;
    agents: number;
  } | null;
  hook_matchers?: Array<{
    matcher?: string;
    matcher_withheld?: boolean;
    count: number;
    commands: Array<{
      executable: string;
      preloop_managed: boolean;
      script?: boolean;
      in_project?: boolean;
    }>;
  }>;
  /** Schema 5 decision metadata; hosts only, never URLs or paths. */
  marketplace?: string;
  homepage_host?: string;
  repository_host?: string;
  license?: string;
  modified_at?: string;
  tools_declared?: boolean;
  allowed_tools?: string[];
  hook_events?: string[];
  bundle_names?: {
    skills?: string[];
    commands?: string[];
    agents?: string[];
    mcp_servers?: string[];
  } | null;
  transport?: '' | 'stdio' | 'http' | 'sse';
  command?: string;
  url_host?: string;
}
export type ExtensionCapabilityKey =
  | 'shell'
  | 'files_read'
  | 'files_write'
  | 'network'
  | 'hooks'
  | 'mcp'
  | 'scripts'
  | 'unknown';
export interface ExtensionCapability {
  key: ExtensionCapabilityKey;
  label: string;
}
export interface ExtensionKey {
  details?: ExtensionDetails | null;
  agent_kind: string;
  extension_kind:
    'plugin' | 'skill' | 'hook' | 'command' | 'mcp_server' | 'subagent';
  extension_id: string;
  approval_state: ExtensionApprovalState;
  /** Derived on the server from details; absent on older servers. */
  capabilities?: ExtensionCapability[];
  /** Undefined means the decision could not be read; null means no constraint. */
  version_constraint?: string | null;
  /** Absent on older servers; null when not approved. */
  approval_mode?: ExtensionApprovalMode | null;
  /**
   * A hook whose every command is Preloop's own; approved by default.
   * Absent on older servers, which `isPreloopHook` covers from details.
   */
  preloop_managed?: boolean;
}
/**
 * Claude Code telemetry evidence: seats whose sessions loaded the extension
 * in the last 90 days (#2869). Null when the account has no evidence at all.
 */
export interface ExtensionLoaded {
  seats: number;
  last_loaded_at: string | null;
}
export interface InstalledExtension extends ExtensionKey {
  fingerprint: string;
  profile_ref: string;
  id_hashed: boolean;
  version: string | null;
  source_kind: ExtensionSource;
  source_ref_hash: string | null;
  scope: 'user' | 'project' | 'managed';
  load_state?: 'installed_but_not_loaded' | null;
  project_ref_hash: string | null;
  enabled: 'true' | 'false' | 'unknown';
  present: boolean;
  first_seen_at: string;
  last_seen_at: string;
  effective_state?: ExtensionEffectiveState;
  content_hash?: string | null;
  content_hash_status?: ContentHashStatus;
  loaded?: ExtensionLoaded | null;
}
export function extensionScopeLabel(
  scope: InstalledExtension['scope']
): string {
  return { user: 'User', project: 'Project', managed: 'Managed' }[scope];
}

export interface ExtensionAggregate extends ExtensionKey {
  device_count: number;
  versions: string[];
  source_kinds: ExtensionSource[];
  /** Worst per-device state among the devices this row counts. */
  effective_state?: ExtensionEffectiveState;
  pin_count?: number;
  content_hashes?: ContentHashBucket[];
  /** Earliest first sighting across devices; absent on older servers. */
  first_seen_at?: string | null;
  /** People whose credentials reported it; absent on older servers. */
  people_count?: number;
  /** Up to 20 device fingerprints carrying it, to name inline. */
  device_refs?: string[];
  /** Up to 20 users whose reports include it. */
  person_ids?: string[];
  last_seen_at?: string | null;
  loaded?: ExtensionLoaded | null;
  /** Seen only in Claude Code telemetry; no device inventory lists it. */
  evidence_only?: boolean;
}
export interface ExtensionCoverage {
  fingerprint: string;
  collector_version: string | null;
  completeness: 'complete' | 'partial' | 'unknown';
  reasons: string[];
  /** When the device's latest report ended; absent on older servers. */
  reported_at?: string | null;
  /** Kinds that report did not fully list; null when it made no per-kind claims. */
  partial_kinds?: string[] | null;
}
export interface ExtensionPage {
  coverage?: ExtensionCoverage[];
  items: (InstalledExtension | ExtensionAggregate)[];
  next_cursor: string | null;
  completeness: 'complete' | 'partial' | 'unknown';
}
export interface ExtensionFilters {
  q?: string;
  extension_kind?: ExtensionKey['extension_kind'];
  extension_id?: string;
  fingerprint?: string;
  agent_kind?: string;
  state?: ExtensionEffectiveState;
  source_kind?: ExtensionSource;
  capability?: ExtensionCapabilityKey;
  /** Only extensions whose latest report came from this user. */
  person_id?: string;
  /** Only approvals from before Approve pinned content. */
  approval_mode?: 'legacy_any_version';
  /** The needs_decision filter matches the actionable rows in the device counts. */
  verdict?: 'needs_decision' | 'not_allowed' | 'approved';
  cursor?: string;
}

/** One device's present extensions by verdict; `changed` is inside `needs_decision`. */
export interface DeviceExtensionCounts {
  fingerprint: string;
  total: number;
  needs_decision: number;
  not_allowed: number;
  changed: number;
}

/** Every device's extension counts in one request, keyed by fingerprint. */
export async function getDeviceExtensionCounts(): Promise<
  Map<string, DeviceExtensionCounts>
> {
  const page = await request<{ items: DeviceExtensionCounts[] }>(
    '/discovery-extensions/device-counts'
  );
  return new Map(page.items.map((row) => [row.fingerprint, row]));
}
export interface ExtensionDecision {
  approval_state: ExtensionApprovalState;
  version_constraint: string | null;
  note: string | null;
  pins?: ExtensionPin[];
  content_scope?: ExtensionContentScope | null;
  approval_mode?: ExtensionApprovalMode | null;
}

/** Resolve permissions before offering account-wide decisions. */
export async function extensionAccess(): Promise<{
  view: boolean;
  manage: boolean;
}> {
  const user = await getUserProfile();
  return {
    view: hasFleetPermission(user, 'view_agents'),
    manage: hasFleetPermission(user, 'manage_agents'),
  };
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents${path}`,
    options
  );
  if (!response.ok)
    throw new Error(`Extension request failed (${response.status})`);
  return response.json() as Promise<T>;
}

export interface ExtensionPolicyFile {
  schema: 'preloop.extension-policy.v1';
  account_ref: string;
  generated_at: string;
  entries: Array<{
    agent_kind: string;
    extension_kind: ExtensionKey['extension_kind'];
    extension_id: string;
    approval_state: ExtensionApprovalState;
    version_constraint: string | null;
    content_hashes: string[];
    content_scope?: ExtensionContentScope | null;
  }>;
}

/** Fetch the offline policy file. It has no notes, credentials, or device data. */
export async function fetchExtensionPolicyText(): Promise<string> {
  const policy = await request<ExtensionPolicyFile>(
    '/extension-approvals/export?content_scope=true'
  );
  return `${JSON.stringify(policy, null, 2)}\n`;
}

/** Count account-wide identities without reading rows or approval decisions. */
export async function getExtensionCount(): Promise<number> {
  return (await request<{ count: number }>('/discovery-extensions/count'))
    .count;
}

/** Coverage of one device's latest report, without its extension rows. */
export async function getDeviceCoverage(
  fingerprint: string
): Promise<ExtensionCoverage | null> {
  const params = new URLSearchParams({ limit: '1', fingerprint });
  const page = await request<ExtensionPage>(`/discovery-extensions?${params}`);
  return page.coverage?.find((row) => row.fingerprint === fingerprint) ?? null;
}
export async function getExtensions(
  filters: ExtensionFilters = {}
): Promise<ExtensionPage> {
  const params = new URLSearchParams({ limit: '200' });
  if (!filters.fingerprint) params.set('group', 'extension');
  for (const [key, value] of Object.entries(filters))
    if (value) params.set(key, value);
  // The inventory DTO omits constraints. Read the account's decisions in
  // parallel with the page, through the paginated list, not once per row.
  const [page, constraints] = await Promise.all([
    request<ExtensionPage>(`/discovery-extensions?${params}`),
    cachedVersionConstraints().catch(() => null),
  ]);
  return {
    ...page,
    items: page.items.map((row) => ({
      ...row,
      // Undefined means the constraint could not be read; null means none.
      version_constraint: constraints
        ? (constraints.get(approvalPath(row)) ?? null)
        : undefined,
    })),
  };
}

/** How long one constraint scan serves later pages and filter changes. */
export const CONSTRAINT_CACHE_MS = 60_000;
let constraintCache: {
  at: number;
  value: Promise<Map<string, string | null>>;
} | null = null;

/** Drop the constraint scan so the next read sees a decision just written. */
export function invalidateVersionConstraints(): void {
  constraintCache = null;
}

// Constraints are account data: sign-out and account switches drop them.
onApiCachesInvalidated(invalidateVersionConstraints);

/**
 * One account scan serves the first page, Load more and filter changes.
 * The console never edits constraints, so a short reuse window is safe; a
 * failed scan is not kept.
 */
function cachedVersionConstraints(): Promise<Map<string, string | null>> {
  const now = Date.now();
  if (!constraintCache || now - constraintCache.at > CONSTRAINT_CACHE_MS) {
    const value = getVersionConstraints();
    constraintCache = { at: now, value };
    value.catch(() => {
      if (constraintCache?.value === value) constraintCache = null;
    });
  }
  return constraintCache.value;
}

/** Every stored version constraint, keyed by approval path. */
async function getVersionConstraints(): Promise<Map<string, string | null>> {
  const constraints = new Map<string, string | null>();
  let cursor: string | null = null;
  // Bounded: 20 pages of 500 decisions.
  for (let page = 0; page < 20; page++) {
    const params = new URLSearchParams({ limit: '500' });
    if (cursor) params.set('cursor', cursor);
    const list = await request<{
      items: (ExtensionKey & { version_constraint: string | null })[];
      next_cursor: string | null;
    }>(`/extension-approvals?${params}`);
    for (const row of list.items)
      constraints.set(approvalPath(row), row.version_constraint);
    cursor = list.next_cursor;
    if (!cursor) return constraints;
  }
  throw new Error('Too many extension decisions to read constraints');
}

const approvalPath = (extension: ExtensionKey): string =>
  [extension.agent_kind, extension.extension_kind, extension.extension_id]
    .map(encodeURIComponent)
    .join('/');

/** Read pins for one extension; an extension with no decision has none. */
export async function getExtensionPins(
  extension: ExtensionKey
): Promise<ExtensionPin[]> {
  return (await getExtensionDecision(extension))?.pins ?? [];
}

/** Read one visible decision; a missing decision has no constraint or pins. */
async function getExtensionDecision(
  extension: ExtensionKey
): Promise<ExtensionDecision | null> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/extension-approvals/${approvalPath(extension)}`
  );
  if (response.status === 404) return null;
  if (!response.ok)
    throw new Error(`Extension request failed (${response.status})`);
  return response.json() as Promise<ExtensionDecision>;
}

/** One content an Approve would pin, in terms a person can check. */
export interface CurrentContent {
  content_hash: string;
  versions: string[];
  device_count: number;
  /** Short device identifier when exactly one device reports it. */
  device: string | null;
  last_seen_at: string;
}

/** Version, devices and last report of what an Approve would pin. */
export async function getCurrentContents(
  extension: Pick<
    ExtensionKey,
    'agent_kind' | 'extension_kind' | 'extension_id'
  >
): Promise<CurrentContent[]> {
  return (
    (
      await request<{ contents?: CurrentContent[] }>(
        `/extension-approvals/${approvalPath(extension as ExtensionKey)}/current-hashes`
      )
    ).contents ?? []
  );
}

/** The content hashes an Approve would pin right now. */
export async function getCurrentHashes(
  extension: Pick<
    ExtensionKey,
    'agent_kind' | 'extension_kind' | 'extension_id'
  >
): Promise<string[]> {
  return (
    await request<{ content_hashes: string[] }>(
      `/extension-approvals/${approvalPath(extension as ExtensionKey)}/current-hashes`
    )
  ).content_hashes;
}

/** Approve one exact content hash under an approved extension. */
export function addExtensionPin(
  extension: ExtensionKey,
  content_hash: string
): Promise<ExtensionPin> {
  return request(`/extension-approvals/${approvalPath(extension)}/pins`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ content_hash, version: null, note: null }),
  });
}

export async function deleteExtensionPin(
  extension: ExtensionKey,
  pinId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/extension-approvals/${approvalPath(extension)}/pins/${encodeURIComponent(pinId)}`,
    { method: 'DELETE' }
  );
  if (!response.ok)
    throw new Error(`Extension request failed (${response.status})`);
}

/** Preserve existing notes/constraints when the table changes only the state.
 *
 * Approving pins the content the server holds now unless ``options`` asks
 * for any version. With ``contentHash`` this is "Approve this exact
 * content": the approval and that one pin are written in one request.
 */
export async function setExtensionApproval(
  extension: ExtensionKey,
  approval_state: ExtensionApprovalState,
  contentHash?: string,
  options: ApproveOptions = {}
): Promise<void> {
  const path = approvalPath(extension);
  invalidateVersionConstraints();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/extension-approvals/${path}`
  );
  if (!response.ok && response.status !== 404)
    throw new Error(`Extension request failed (${response.status})`);
  const existing: ExtensionDecision | null = response.ok
    ? await response.json()
    : null;
  await request(`/extension-approvals/${path}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      approval_state,
      version_constraint: existing?.version_constraint ?? null,
      note:
        options.note !== undefined
          ? options.note?.trim() || null
          : (existing?.note ?? null),
      ...(contentHash
        ? { pin: { content_hash: contentHash, version: null, note: null } }
        : {}),
      ...(options.contentScope ? { content_scope: options.contentScope } : {}),
      ...(options.keepExistingPins ? { keep_existing_pins: true } : {}),
    }),
  });
}

/** Change account-wide states in one transaction; approving pins each item's current content. */
export async function setBulkExtensionApproval(
  rows: ExtensionKey[],
  approval_state: 'approved' | 'unapproved',
  onlyUndecided = false
): Promise<void> {
  const extensions = rows.map(
    ({ agent_kind, extension_kind, extension_id }) => ({
      agent_kind,
      extension_kind,
      extension_id,
    })
  );
  let saved = 0;
  try {
    while (saved < extensions.length) {
      const batch = extensions.slice(saved, saved + 500);
      await request('/extension-approvals/bulk', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          approval_state,
          extensions: batch,
          ...(onlyUndecided ? { only_undecided: true } : {}),
        }),
      });
      saved += batch.length;
    }
  } catch (error) {
    if (!saved) throw error;
    throw new Error(
      `Processed ${saved} of ${extensions.length} extensions. ${error instanceof Error ? error.message : 'The remaining decisions could not be saved.'}`
    );
  } finally {
    if (saved) invalidateVersionConstraints();
  }
}

/** Read device observations for exactly one extension, without aggregation. */
export async function getExtensionDevices(
  row: ExtensionKey,
  cursor?: string
): Promise<ExtensionPage> {
  const params = new URLSearchParams({
    limit: '200',
    agent_kind: row.agent_kind,
    extension_kind: row.extension_kind,
    extension_id: row.extension_id,
  });
  if (cursor) params.set('cursor', cursor);
  return request<ExtensionPage>(`/discovery-extensions?${params}`);
}

/** Most pages a detail view follows before it says the list is partial. */
export const DETAIL_PAGE_LIMIT = 10;

/**
 * Follow `next_cursor` until the list ends or `maxPages` were read. The
 * result's `next_cursor` stays set when the cap cut the list short, so a
 * view can say more rows exist.
 */
export async function allPages(
  fetchPage: (cursor?: string) => Promise<ExtensionPage>,
  maxPages = DETAIL_PAGE_LIMIT
): Promise<ExtensionPage> {
  const first = await fetchPage();
  const items = [...first.items];
  let cursor = first.next_cursor;
  for (let page = 1; cursor && page < maxPages; page += 1) {
    const next = await fetchPage(cursor);
    items.push(...next.items);
    cursor = next.next_cursor;
  }
  return { ...first, items, next_cursor: cursor };
}
