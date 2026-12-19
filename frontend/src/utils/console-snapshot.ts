import {
  ApiError,
  currentUserProfile,
  getUserProfile,
  type UserProfile,
} from '../api';
import {
  currentConsoleSession,
  hasCurrentConsoleLogin,
  matchesConsoleReader,
} from '../console-session';
import { hasPermission } from '../permissions';

const PREFIX = 'preloop:console-snapshot:v1:';
const OWNER_KEY = PREFIX + 'owner';
const ENTRY_PREFIX = PREFIX + 'entry:';
const MAX_AGE_MS = 24 * 60 * 60 * 1000;
const MAX_ENTRIES = 32;
const MAX_ENTRY_LENGTH = 32 * 1024;

// A reader expecting a price would display a counter-only entry as zero.
export const LEGACY_FLOW_SNAPSHOT_PREFIX = 'flows-summary-v1:';
export const FLOW_SNAPSHOT_PREFIX = 'flows-summary-v2:';
export const MODEL_CATALOGUE_KEY = 'models:v1:catalogue';
export const LEGACY_MODEL_USAGE_KEY = 'models:v1:usage:30d';
export const MODEL_USAGE_KEY = 'models:v2:usage:30d';

/** A refused list read invalidates every range, including older formats. */
export function removeFlowSnapshots(scope: ConsoleSnapshotScope | null): void {
  if (isCurrent(scope)) removeListSnapshots(scope.owner, 'flows');
}

export function removeModelSnapshots(scope: ConsoleSnapshotScope | null): void {
  if (isCurrent(scope)) removeListSnapshots(scope.owner, 'models');
}

export interface ConsoleSnapshotScope {
  readonly owner: string;
  readonly generation: number;
}

interface Snapshot {
  owner: string;
  savedAt: number;
  value: unknown;
}

let generation = 0;
let owner: string | null = null;
let verifiedCredential: string | null = null;
const memory = new Map<string, Snapshot>();

function accessToken(): string | null {
  try {
    return localStorage.getItem('accessToken');
  } catch {
    return null;
  }
}

function storedEntries(): string[] {
  return Object.keys(localStorage).filter((key) =>
    key.startsWith(ENTRY_PREFIX)
  );
}

function forgetSnapshots(): void {
  memory.clear();
  try {
    for (const key of storedEntries()) localStorage.removeItem(key);
    localStorage.removeItem(OWNER_KEY);
  } catch {
    // A blocked or full browser store should not affect the API-backed view.
  }
}

/** Invalidate captured scopes even when an authenticated token rotates. */
export function resetConsoleSnapshotScopes(): void {
  generation += 1;
  verifiedCredential = null;
  if (!accessToken()) {
    owner = null;
    forgetSnapshots();
  }
}

function snapshotOwner(
  profile: Pick<
    UserProfile,
    'account_id' | 'id' | 'is_superuser' | 'permissions'
  >
): string {
  return JSON.stringify([
    profile.account_id,
    profile.id,
    profile.is_superuser === true,
    Array.isArray(profile.permissions)
      ? [...new Set(profile.permissions)].sort()
      : null,
  ]);
}

/** Resolve through the authenticated profile, which the API coalesces. */
export async function getConsoleSnapshotScope(
  requiredPermissions: readonly string[] = []
): Promise<ConsoleSnapshotScope | null> {
  const credential = accessToken();
  if (!credential) return null;
  const started = generation;
  try {
    const profile = await getUserProfile();
    if (
      started !== generation ||
      credential !== accessToken() ||
      !profile.id ||
      !profile.account_id ||
      profile.enroll_only
    ) {
      return null;
    }
    const identity = snapshotOwner(profile);
    if (owner !== identity) {
      memory.clear();
      owner = identity;
    }
    try {
      if (localStorage.getItem(OWNER_KEY) !== identity) {
        forgetSnapshots();
        localStorage.setItem(OWNER_KEY, identity);
      }
    } catch {
      // Continue with the in-memory cache when storage is unavailable.
    }
    if (
      !requiredPermissions.every((permission) =>
        hasPermission(profile.permissions, permission)
      )
    ) {
      return null;
    }
    verifiedCredential = credential;
    return { owner: identity, generation: started };
  } catch {
    return null;
  }
}

function isCurrent(
  scope: ConsoleSnapshotScope | null
): scope is ConsoleSnapshotScope {
  return (
    scope !== null &&
    scope.generation === generation &&
    scope.owner === owner &&
    verifiedCredential !== null &&
    accessToken() === verifiedCredential
  );
}

function isRecent(snapshot: Snapshot, scope: ConsoleSnapshotScope): boolean {
  const age = Date.now() - snapshot.savedAt;
  return (
    snapshot.owner === scope.owner &&
    typeof snapshot.savedAt === 'number' &&
    age >= 0 &&
    age <= MAX_AGE_MS &&
    snapshot.value != null
  );
}

function readSnapshot(
  scope: ConsoleSnapshotScope | null,
  key: string
): Snapshot | null {
  if (!isCurrent(scope)) return null;
  const storageKey = ENTRY_PREFIX + key;
  const cached = memory.get(storageKey);
  try {
    const storedOwner = localStorage.getItem(OWNER_KEY);
    if (storedOwner && storedOwner !== scope.owner) return null;
    const raw = localStorage.getItem(storageKey);
    if (raw && storedOwner === scope.owner) {
      const snapshot = JSON.parse(raw) as Snapshot;
      if (snapshot && isRecent(snapshot, scope)) {
        return cached &&
          isRecent(cached, scope) &&
          cached.savedAt > snapshot.savedAt
          ? cached
          : snapshot;
      }
      localStorage.removeItem(storageKey);
    }
  } catch {
    // Malformed entries and unavailable storage are cache misses.
  }
  return cached && isRecent(cached, scope) ? cached : null;
}

export function readConsoleSnapshot<T>(
  scope: ConsoleSnapshotScope | null,
  key: string
): T | null {
  return (readSnapshot(scope, key)?.value as T | undefined) ?? null;
}

/**
 * Prefer the current format even if an older tab has written more recently.
 * Project before display or storage and preserve the original expiry on import.
 */
export function readMigratedSnapshot<T>(
  scope: ConsoleSnapshotScope | null,
  key: string,
  legacyKey: string,
  project: (value: T) => T | null
): T | null {
  const current = readSnapshot(scope, key);
  const legacy = readSnapshot(scope, legacyKey);
  if (legacy) removeConsoleSnapshot(scope, legacyKey);
  const snapshot = current ?? legacy;
  if (!snapshot) return null;
  const value = project(snapshot.value as T);
  if (!current && value !== null)
    saveSnapshot(scope, key, value, snapshot.savedAt);
  return value;
}

export function writeConsoleSnapshot<T>(
  scope: ConsoleSnapshotScope | null,
  key: string,
  value: T
): void {
  saveSnapshot(scope, key, value, Date.now());
}

function saveSnapshot(
  scope: ConsoleSnapshotScope | null,
  key: string,
  value: unknown,
  savedAt: number
): void {
  if (!isCurrent(scope)) return;
  const storageKey = ENTRY_PREFIX + key;
  const snapshot = { owner: scope.owner, savedAt, value };
  let raw: string;
  try {
    raw = JSON.stringify(snapshot);
  } catch {
    return;
  }
  if (raw.length > MAX_ENTRY_LENGTH) {
    removeConsoleSnapshot(scope, key);
    return;
  }
  try {
    if (localStorage.getItem(OWNER_KEY) === scope.owner) {
      const otherEntries = storedEntries().filter(
        (entry) => entry !== storageKey
      );
      for (const entry of otherEntries.slice(
        0,
        Math.max(0, otherEntries.length - MAX_ENTRIES + 1)
      )) {
        localStorage.removeItem(entry);
      }
      localStorage.setItem(storageKey, raw);
      memory.delete(storageKey);
      return;
    }
  } catch {
    // The in-memory fallback preserves navigation when persistence is blocked.
  }
  memory.delete(storageKey);
  memory.set(storageKey, snapshot);
  if (memory.size > MAX_ENTRIES) {
    const oldest = memory.keys().next().value;
    if (oldest) memory.delete(oldest);
  }
}

export function removeConsoleSnapshot(
  scope: ConsoleSnapshotScope | null,
  key: string
): void {
  removeMatchingSnapshots(scope, (entry) => entry === ENTRY_PREFIX + key);
}

/** Discard a section's saved filters after a mutation or access refusal. */
export function removeConsoleSnapshots(
  scope: ConsoleSnapshotScope | null,
  prefix: string
): void {
  removeMatchingSnapshots(scope, (entry) =>
    entry.startsWith(ENTRY_PREFIX + prefix)
  );
}

function removeMatchingSnapshots(
  scope: ConsoleSnapshotScope | null,
  matches: (entry: string) => boolean
): void {
  if (isCurrent(scope)) removeOwnedSnapshots(scope.owner, matches);
}

function removeOwnedSnapshots(
  identity: string,
  matches: (entry: string) => boolean
): void {
  for (const [key, snapshot] of memory) {
    if (snapshot.owner === identity && matches(key)) memory.delete(key);
  }
  try {
    if (localStorage.getItem(OWNER_KEY) === identity) {
      for (const key of storedEntries()) {
        if (matches(key)) localStorage.removeItem(key);
      }
    }
  } catch {
    // Ignore storage errors.
  }
}

type SavedList = 'flows' | 'models';

function removeListSnapshots(identity: string, list: SavedList): void {
  removeOwnedSnapshots(identity, (entry) =>
    list === 'flows'
      ? entry.startsWith(ENTRY_PREFIX + LEGACY_FLOW_SNAPSHOT_PREFIX) ||
        entry.startsWith(ENTRY_PREFIX + FLOW_SNAPSHOT_PREFIX)
      : entry === ENTRY_PREFIX + MODEL_CATALOGUE_KEY ||
        entry === ENTRY_PREFIX + LEGACY_MODEL_USAGE_KEY ||
        entry === ENTRY_PREFIX + MODEL_USAGE_KEY
  );
}

/**
 * Handle a terminal list refusal before the pager disposes its cache and
 * aborts the read. Optional sorts have already handled their own refusals.
 * A paged reader must never claim another reader's Classic storage.
 */
export async function readPagedList<T>(
  list: SavedList,
  signal: AbortSignal,
  load: () => Promise<T>
): Promise<T> {
  const started = generation;
  const credential = accessToken();
  const session = currentConsoleSession();
  try {
    return await load();
  } catch (error) {
    if (
      !(error instanceof ApiError) ||
      ![401, 403].includes(error.status) ||
      signal.aborted ||
      started !== generation ||
      !credential ||
      credential !== accessToken() ||
      session?.cache !== currentConsoleSession()?.cache
    )
      throw error;

    const reader = currentUserProfile();
    if (reader) {
      if (matchesConsoleReader(reader))
        removeListSnapshots(snapshotOwner(reader), list);
    } else if (session && hasCurrentConsoleLogin()) {
      // The profile can expire while the verified frame is still mounted.
      // Do not wait on another request to handle a denial. The frame knows
      // the membership and grants, but does not store the superuser flag.
      const { account, effectivePerson } = session.cache.scope;
      const member = {
        account_id: account,
        id: effectivePerson,
        permissions: session.permissions,
      };
      removeListSnapshots(snapshotOwner(member), list);
      removeListSnapshots(
        snapshotOwner({ ...member, is_superuser: true }),
        list
      );
    }
    throw error;
  }
}
