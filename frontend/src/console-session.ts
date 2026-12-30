/**
 * The authenticated frame's current list session: the person's frame choice,
 * permissions and the one read cache of the resolved scope. The console shell
 * owns it; routed leaves read it before they connect (never from a URL).
 */
import {
  readStatus,
  SectionRefused,
  type ConsoleQuery,
  type ConsoleReadCache,
  type SavedRead,
} from './console-read-cache';
import {
  currentUserProfile,
  onApiCachesInvalidated,
  type UserProfile,
} from './api';
import { getConsoleReaderIdentity } from './utils/console-auth-identity';

export interface ConsoleSession {
  /** The person chose the new frame and both frames are available. */
  enabled: boolean;
  /** The New console has a panel for setup help in this membership. */
  agentOffered?: boolean;
  /** Whether the sidebar offers the People access directory. */
  peopleAccess?: boolean;
  mcpCodeMode?: boolean;
  permissions: string[] | null;
  cache: ConsoleReadCache;
  /** Decision subtotal for the approval preview. Missing until the scoped read succeeds. */
  waiting?: number;
}

let current: ConsoleSession | null = null;
let readerLogin: string | null = null;

// A Classic frame can have a verified reader without a preference cache.
// Keep the identity and the requirement for an allow-list through withdrawal,
// never the old grants. A remounted shell can still see the cached reply.
let frameReader: {
  login: string | null;
  member: string;
  account: string;
  person: string;
  requiresList: boolean;
} | null = null;

// A detached shell can reopen in the same document. Only keep its reader
// until sign-out or a new login. The mounted shell handles resets itself.
let stopWatchingReset: (() => void) | undefined;

export function setConsoleReader(profile: UserProfile | null): void {
  if (!profile) {
    frameReader = null;
    return;
  }
  frameReader ??= {
    login: getConsoleReaderIdentity(),
    member: profile.id,
    account: profile.account_id,
    person: profile.person_id ?? profile.id,
    requiresList: false,
  };
  if (Array.isArray(profile.permissions)) frameReader.requiresList = true;
}

/** Only a verified login can retain its page through a transient error. */
export function hasCurrentConsoleLogin(): boolean {
  return (
    !!frameReader?.login && frameReader.login === getConsoleReaderIdentity()
  );
}

/** Only explicit OSS null can stand in for a list, and only before RBAC is known. */
export function acceptsConsoleProfile(profile: UserProfile): boolean {
  const permissions = profile.permissions;
  if (
    permissions !== null &&
    (!Array.isArray(permissions) ||
      !permissions.every((p) => typeof p === 'string' && p.trim().length > 0))
  )
    return false;
  return (
    !frameReader ||
    (hasCurrentConsoleLogin() &&
      frameReader.member === profile.id &&
      frameReader.account === profile.account_id &&
      frameReader.person === (profile.person_id ?? profile.id) &&
      (!frameReader.requiresList || permissions != null))
  );
}

/** A profile may narrow a frame, but cannot belong to another reader.
 * Older Classic servers can supply a profile without a preferences frame. */
export function matchesConsoleReader(profile: UserProfile): boolean {
  if (
    !profile?.id ||
    profile.enroll_only ||
    currentUserProfile() !== profile ||
    !acceptsConsoleProfile(profile)
  )
    return false;
  if (!current) return true;
  // A known RBAC session cannot switch to OSS on a null reply.
  if (current.permissions !== null && profile.permissions == null) return false;
  const { scope } = current.cache;
  return (
    !current.cache.disposed &&
    readerLogin === getConsoleReaderIdentity() &&
    scope.account === profile.account_id &&
    scope.effectivePerson === profile.id &&
    scope.person === (profile.person_id ?? profile.id)
  );
}

/** The live session, or null before identity resolves or after sign-out. */
export function currentConsoleSession(): ConsoleSession | null {
  return current && !current.cache.disposed ? current : null;
}

/**
 * Read one section of a page in the new console: the kept answer, when this
 * person has one, and the live read behind it. Classic, and a page without a
 * session, only get the live read. A refused section leaves the rest of the
 * page alone and forgets its own copy.
 */
export function readKept<T>(
  query: ConsoleQuery,
  load: (signal?: AbortSignal) => Promise<T>,
  signal?: AbortSignal
): { hit?: SavedRead<T>; refresh: Promise<T> } {
  const session = currentConsoleSession();
  if (!session?.enabled) return { refresh: load(signal) };
  return session.cache.read<T>(
    query,
    async (inner) => {
      try {
        return await load(inner);
      } catch (error) {
        if (readStatus(error) === 403)
          throw new SectionRefused((error as Error).message);
        throw error;
      }
    },
    signal
  );
}

/** Forget kept sections after a change made on this page. */
export function forgetKept(...resources: string[]): void {
  currentConsoleSession()?.cache.invalidate(...resources);
}

/** Called by the shell only. Disposes the previous cache when it changes. */
export function setConsoleSession(next: ConsoleSession | null): void {
  if (current && current.cache !== next?.cache) current.cache.dispose();
  if (current?.cache !== next?.cache)
    readerLogin = next ? getConsoleReaderIdentity() : null;
  current = next;
}

let traversing = false;

/** The shell marks a Back or Forward visit so a list can restore its place. */
export function markHistoryTraversal(on: boolean): void {
  traversing = on;
}

/** Whether the navigation now mounting came from Back or Forward. */
export function isHistoryTraversal(): boolean {
  return traversing;
}

let resolving: Promise<void> | null = null;
let settle: (() => void) | null = null;

/** The shell starts resolving identity and the frame choice. */
export function beginConsoleSession(): void {
  stopWatchingReset?.();
  stopWatchingReset = undefined;
  if (resolving) return;
  resolving = new Promise((resolve) => (settle = resolve));
}

/** Dispose scoped data while keeping the login's permission shape. */
export function endConsoleSession(): void {
  stopWatchingReset ??= onApiCachesInvalidated((reason) => {
    if (reason !== 'refresh') frameReader = null;
  });
  setConsoleSession(null);
  settleConsoleSession();
}

/** The shell's first resolution finished (with or without a session). */
export function settleConsoleSession(): void {
  settle?.();
  resolving = settle = null;
}

/** True while the shell is still resolving identity and the frame choice. */
export function consoleSessionResolving(): boolean {
  return resolving !== null;
}

/**
 * Resolves once the shell knows the person's choice. A leaf attached on a
 * cold page load awaits this before choosing its list; outside a shell it
 * resolves at once.
 */
export function consoleSessionReady(): Promise<ConsoleSession | null> {
  return (resolving ?? Promise.resolve()).then(currentConsoleSession);
}
