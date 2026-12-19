import { getUserProfile } from '../api';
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

/** A refused summary read on either Flows or Agents invalidates every range. */
export function removeFlowSnapshots(scope: ConsoleSnapshotScope | null): void {
  removeConsoleSnapshots(scope, LEGACY_FLOW_SNAPSHOT_PREFIX);
  removeConsoleSnapshots(scope, FLOW_SNAPSHOT_PREFIX);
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
    const identity = JSON.stringify([
      profile.account_id,
      profile.id,
      profile.is_superuser === true,
      Array.isArray(profile.permissions)
        ? [...new Set(profile.permissions)].sort()
        : null,
    ]);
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
  if (!isCurrent(scope)) return;
  for (const key of memory.keys()) {
    if (matches(key)) memory.delete(key);
  }
  try {
    if (localStorage.getItem(OWNER_KEY) === scope.owner) {
      for (const key of storedEntries()) {
        if (matches(key)) localStorage.removeItem(key);
      }
    }
  } catch {
    // Ignore storage errors.
  }
}
