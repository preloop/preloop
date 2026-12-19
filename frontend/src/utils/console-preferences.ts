/** One in-memory snapshot for the current authenticated console membership. */
import {
  ApiError,
  clearBootAccount,
  getFeatures,
  getUserProfile,
  hasConsoleIdentity,
  getAccountDetails,
  isTokenRefresh,
  shareBootAccount,
  type UserProfile,
  type FeaturesResponse,
} from '../api';
import {
  fetchConsoleNavigation,
  fetchConsolePreferences,
  patchConsolePreferences,
} from '../console-preferences-api';
import type { Membership } from '../hierarchy-api';
import type { PinDescriptor } from '../console-pins';
import { LOCATION_CHANGED, normalizePath, router } from '../router';
import { isReportLink } from '../weekly-report-routes';
import { hasPermission } from '../permissions';

export const revealableEntries = [
  'agents',
  'people',
  'devices',
  'tools',
  'models',
  'rules',
  'flows',
  'runs',
  'sessions',
  'spend',
  'reports',
] as const;
export type RevealableEntry = (typeof revealableEntries)[number];
export type NavigationEntry =
  | RevealableEntry
  | 'home'
  | 'inbox'
  | 'audit'
  | 'settings'
  | 'invite'
  | 'emergency';
export type ConsoleSection =
  'usage' | 'activity' | 'delivery' | 'compliance' | 'gateway' | 'inventory';

export interface ConsolePreferences {
  scope: string;
  revision: string;
  impersonating: boolean;
  new_console: boolean | null;
  revealed: RevealableEntry[];
  show_everything: boolean;
  sections: Partial<Record<ConsoleSection, boolean>>;
  home_tab: 'briefing' | 'map' | null;
  pins?: PinDescriptor[];
  pin_scope?: string | null;
  usage_unit?: 'dollars' | 'tokens' | null;
}
export type ConsolePreferenceUpdate = Partial<
  Omit<ConsolePreferences, 'scope' | 'revision' | 'impersonating' | 'pin_scope'>
>;
export interface ConsoleNavigation {
  outcomes?: readonly string[];
  scope: string;
  permission_revision: string;
  preview_access?: boolean;
  children: Partial<Record<NavigationEntry, string[]>>;
  exists: Partial<Record<NavigationEntry, boolean>>;
  sections: ConsoleSection[];
}

const defaults: ConsolePreferences = {
  scope: '',
  revision: '',
  impersonating: false,
  new_console: null,
  revealed: [],
  show_everything: false,
  sections: {},
  home_tab: null,
};
export type PreferenceChange = 'preferences' | 'reset' | 'navigation';
type PreferenceListener = (change: PreferenceChange) => void;
const listeners = new Set<PreferenceListener>();
export const CONSOLE_INVALIDATION_KEY = 'preloop.console.changed';
const FRAME_CHOICE_TIMEOUT_MS = 1000;
let framesReady = false;
let preferences = defaults;
const optimistic = new Set<ConsolePreferenceUpdate>();
let navigation: ConsoleNavigation | null = null;
let identity = new AbortController();
let reading: Promise<void> | undefined;
let projecting: Promise<ConsoleNavigation | null> | undefined;
let initialMask: Promise<ConsoleNavigation | null> | undefined;
/** The foreign scope last answered by a reread, so a mismatch rereads once. */
let resyncedScope: string | undefined;
let writes = Promise.resolve();
let version = 0;
let initialViews: string | undefined;
let checkingViews = 0;
let stale = false;
let pending: 'overview' | 'switch' | undefined;
let returnTo: { from: string; to: string } | undefined;
let comparison = consumeClassicComparison();
/** Tests only: a choice that a mounted shell's own read cannot overwrite. */
let testChoice: boolean | null = null;

/** Consume the document's flag before the router sees it. A clean reload exits. */
function consumeClassicComparison(): { scope?: string } | undefined {
  const { pathname, search, hash } = location;
  if (!/^\/console(?:\/|$)/.test(pathname) || !search) return;

  // Count encoded keys too, but accept only one literal ui=classic. Keep the
  // other fields verbatim, including repeated filters and their escaping.
  const fields = search.slice(1).split('&');
  const keep = fields.filter(
    (field) => !new URLSearchParams('?' + field).has('ui')
  );
  if (keep.length === fields.length) return;
  const query = keep.length ? '?' + keep.join('&') : '';
  history.replaceState(history.state, '', pathname + query + hash);
  if (keep.length + 1 === fields.length && fields.includes('ui=classic'))
    return {};
}

export function getConsolePreferences(): Readonly<ConsolePreferences> {
  let snapshot = preferences;
  for (const change of optimistic) snapshot = merge(snapshot, change);
  // A revoked destination stays in the saved union for later restoration.
  if (!navigation) return snapshot;
  const { children } = navigation;
  return {
    ...snapshot,
    revealed: snapshot.revealed.filter((id) => children[id]?.length),
  };
}

export function isNewConsole(): boolean {
  if (testChoice !== null) return testChoice;
  return !comparison && framesReady && preferences.new_console === true;
}

/** A comparison has a known frame even though its switch is hidden. */
export function isClassicConsoleKnown(): boolean {
  if (comparison) return framesReady;
  return !isNewConsole() && consoleSwitchState() !== 'hidden';
}

/** Run the leave guard without starting Briefing on the way to Classic. */
export function returningToOverview(): boolean {
  return pending === 'overview';
}

export function getNavigation(): ConsoleNavigation | null {
  return navigation;
}

export function consoleSwitchState():
  'hidden' | 'loading' | 'ready' | 'saving' {
  if (comparison || !framesReady) return 'hidden';
  if (!preferences.scope) return reading ? 'loading' : 'hidden';
  return pending ? 'saving' : 'ready';
}

export function subscribeConsolePreferences(
  listener: PreferenceListener
): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export { subscribeConsolePreferences as subscribe };

function notify(reason?: PreferenceReset): void {
  listeners.forEach((listener) => listener(reason));
}

function reset(reason: PreferenceReset = 'revoked'): void {
  identity.abort();
  identity = new AbortController();
  preferences = defaults;
  initialViews = undefined;
  optimistic.clear();
  clearNavigation();
  reading = returnTo = undefined;
  writes = Promise.resolve();
  stale = false;
  pending = undefined;
  version++;
  notify(reason);
}

interface ConsoleFrame {
  profile: UserProfile | null;
  profileDenied: boolean;
  features: FeaturesResponse | null;
}

interface FrameAccount {
  accountName: string;
  memberships?: Membership[] | null;
}

let account: FrameAccount | undefined;

export function getFrameAccount(): FrameAccount | undefined {
  return isNewConsole() ? account : undefined;
}

function clearNavigation(): void {
  clearBootAccount();
  navigation = null;
  projecting = initialMask = undefined;
  account = undefined;
}

/** Read the label before publishing the new frame, including an in-place switch. */
async function readAccount(
  profile: UserProfile,
  multi: boolean,
  signal: AbortSignal
): Promise<FrameAccount> {
  const accountId = profile.account_id;
  if (multi) {
    const [rows, control] = await Promise.all([
      import('../hierarchy-api')
        .then((api) => {
          signal.throwIfAborted();
          return api.getMemberships();
        })
        .catch(() => []),
      import('../views/authed/hierarchy/account-switcher').catch(() => null),
    ]);
    const member =
      Array.isArray(rows) && rows.find((row) => row.account_id === accountId);
    if (control && member)
      return {
        accountName: member.account_name || 'Account',
        memberships: rows,
      };
  }
  signal.throwIfAborted();
  const details = await getAccountDetails({ passive: true }).catch(() => null);
  signal.throwIfAborted();
  if (details && !preferences.scope) shareBootAccount(profile, details);
  const name =
    details?.id === accountId && typeof details.organization_name === 'string'
      ? details.organization_name.trim()
      : '';
  return {
    accountName: name || 'Account',
    memberships: multi ? null : undefined,
  };
}

interface FrameReads {
  profile: Promise<UserProfile | null>;
  features: Promise<FeaturesResponse | null>;
  choice: Promise<void>;
}

/** The router and shell share the same identity and optional preference reads. */
function readFrame(): FrameReads {
  const profile = getUserProfile().catch(() => null);
  const features = getFeatures().catch(() => null);
  const choice = setConsoleFramesAvailable(true);
  return { profile, features, choice };
}

let boot: FrameReads | undefined;

/** A deliberate retry replaces the failed boot without changing the saved frame. */
export function invalidateConsoleFrame(): void {
  boot = prepared = initialMask = undefined;
}

/** Resolve once per identity. Discard a superseded read even if fetch ignored abort. */
export async function prepareConsoleFrame(): Promise<ConsoleFrame | null> {
  const attempt = (boot ??= readFrame());
  const [profile, features] = await Promise.all([
    attempt.profile,
    attempt.features,
    attempt.choice,
  ]);
  if (attempt !== boot) return null;
  // The router has already run the departing leaf's leave guard. Resolve
  // the sibling's choice before matching or loading the destination.
  if (data.profile && !data.profile.enroll_only && stale && !pending)
    await loadConsolePreferences('navigation');
  if (attempt !== boot) return null;
  prepared = data;
  return data;
}

/** The shared shell opts in only once it can render BOTH frames. */
export function setConsoleFramesAvailable(ready: boolean): Promise<void> {
  framesReady = ready;
  if (!ready) {
    boot = undefined;
    reset();
  }
  return ready ? loadConsolePreferences() : Promise.resolve();
}

/** A missing or unreachable preference service starts in the classic frame. */
export function loadConsolePreferences(
  change: 'preferences' | 'navigation' = 'preferences'
): Promise<void> {
  if (reading) return reading;
  if (!localStorage.getItem('accessToken')) {
    comparison = undefined;
    if (preferences.scope) reset();
    return Promise.resolve();
  }
  const { signal } = identity;
  const start = version;
  stale = false;
  reading = readChoice(signal)
    .then(async (data) => {
      if (signal.aborted || start !== version) return;
      if (
        !data ||
        typeof data.scope !== 'string' ||
        !data.scope ||
        typeof data.revision !== 'string' ||
        !data.revision ||
        !Array.isArray(data.revealed) ||
        !(data.new_console === null || typeof data.new_console === 'boolean')
      ) {
        reset('unavailable');
        return;
      }
      // Remember the first scope even across an unavailable preference read.
      if (comparison) {
        comparison.scope ??= data.scope;
        if (comparison.scope !== data.scope) comparison = undefined;
      }
      if (preferences.scope && preferences.scope !== data.scope) {
        reset();
        return;
      }
      if (data.impersonating && preferences.scope === data.scope) return;
      await prepareChoice(data, signal);
      if (signal.aborted || start !== version) return;
      preferences = data;
      if (!isNewConsole()) clearNavigation();
    })
    .catch((error: unknown) => {
      if (signal.aborted || start !== version) return;
      if (error instanceof ApiError && error.status === 401) {
        comparison = undefined;
        reset();
      } else if (
        needsChoice ||
        (error instanceof ApiError && error.status === 403)
      )
        reset('unavailable');
    })
    .finally(() => {
      window.clearTimeout(timer);
      if (!signal.aborted) {
        reading = undefined;
        notify(change);
      }
    });
  notify();
  return reading;
}

/** Refresh the authorized mask without replacing a valid hit on a transient error. */
export function loadNavigation(): Promise<ConsoleNavigation | null> {
  if (projecting) return projecting;
  if (!isNewConsole()) return Promise.resolve(null);
  const { signal } = identity;
  const read = initialMask ?? fetchConsoleNavigation(signal);
  initialMask = undefined;
  const request = read
    .then((data) => {
      if (projecting !== request || !isNewConsole()) return null;
      if (!data || data.scope !== preferences.scope) {
        reset();
        // A mask from another scope means this person moved (for example in
        // another tab). The reset aborted any read in flight, so read the
        // new scope's choice once; the shell then reverifies access.
        if (data && data.scope !== resyncedScope) {
          resyncedScope = data.scope;
          void loadConsolePreferences();
        }
        return null;
      }
      resyncedScope = undefined;
      navigation = data;
      notify();
      return data;
    })
    .catch((error: unknown) => {
      if (projecting !== request) return null;
      if (error instanceof ApiError && [401, 403].includes(error.status))
        reset();
      throw error;
    })
    .finally(() => {
      if (projecting === request) projecting = undefined;
    });
  projecting = request;
  return request;
}

function merge(
  base: ConsolePreferences,
  patch: ConsolePreferenceUpdate
): ConsolePreferences {
  return {
    ...base,
    ...patch,
    sections: { ...base.sections, ...patch.sections },
    revealed: [...new Set([...base.revealed, ...(patch.revealed ?? [])])],
  };
}

/** Consume the shell's authenticated boot once, only on that same route. */
export function takeInitialViews(): boolean {
  const match = !stale && initialViews === location.pathname + location.search;
  initialViews = undefined;
  return match;
}

/** A shortcut is never an authority. Verify the exact selection before opening.
 * Keep a failed read distinct from a successful empty collection.
 */
export async function refreshPersonalViews(
  signal: AbortSignal
): Promise<boolean> {
  const { scope } = preferences;
  const start = version;
  const lifetime = identity.signal;
  if (!scope || !isNewConsole() || preferences.impersonating || pending)
    return false;
  const attempt = ++checkingViews;
  const data = await fetchConsolePreferences(signal).catch(() => null);
  if (
    attempt !== checkingViews ||
    lifetime.aborted ||
    signal.aborted ||
    start !== version ||
    pending
  )
    return false;
  if (
    !data ||
    data.scope !== scope ||
    data.impersonating ||
    !data.new_console ||
    !data.revision ||
    !Array.isArray(data.pins)
  ) {
    if (
      data &&
      (data.scope !== scope || !data.new_console || data.impersonating)
    )
      stale = true;
    preferences = { ...preferences, pins: undefined, pin_scope: null };
    notify();
    return false;
  }
  preferences = data;
  stale = false;
  version++;
  notify();
  return true;
}

/** Serialize this tab's intents. Rebase once on a concurrent tab's revision. */
export function updateConsolePreferences(
  patch: ConsolePreferenceUpdate
): Promise<void> {
  if (comparison)
    return Promise.reject(new Error('Console preferences unavailable.'));
  const { signal } = identity;
  // Sidebar reveals and the reversible overlay respond immediately. Frame changes
  // wait for confirmation because they may replace the surrounding chrome.
  const before = preferences;
  const frame = 'new_console' in patch;
  const preview = patch.revealed || patch.show_everything !== undefined;
  if (preview) optimistic.add(patch);
  const save = async (): Promise<void> => {
    signal.throwIfAborted();
    const { scope, impersonating } = preferences;
    if (!scope) throw new Error('Console preferences unavailable.');
    // A queued reveal can outlive the sidebar or a sibling's opt-out.
    if (!frame && (!isNewConsole() || pending || stale))
      throw new Error('Refresh your navigation.');
    if (patch.new_console === false && before.revision !== preferences.revision)
      throw new Error('Confirm the current view.');
    // A replacement is based on the exact order the person saw. Never
    // rebase it on a concurrent permission change, another edit or a switch.
    if (
      patch.pins &&
      (impersonating ||
        before.revision !== preferences.revision ||
        !preferences.pins)
    ) {
      throw new Error('Refresh your pinned views.');
    }
    let saved: ConsolePreferences | null;
    if (impersonating) {
      saved = merge(preferences, patch);
    } else {
      const send = (revision: string) =>
        patchConsolePreferences({ ...patch, revision }, signal);
      try {
        saved = await send(preferences.revision);
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 409 || patch.pins)
          throw error;
        const latest = await fetchConsolePreferences(signal);
        signal.throwIfAborted();
        if (latest?.scope !== scope || latest.impersonating || !latest.revision)
          throw error;
        if (!frame && latest.new_console !== true) {
          stale = true;
          throw error;
        }
        // The revision covers both the frame and account preferences. A
        // newer true may be a fresh opt-in with new work since the warning.
        if (patch.new_console === false) {
          if (typeof latest.new_console !== 'boolean') throw error;
          preferences = latest;
          stale = false;
          version++;
          if (latest.new_console) throw error;
          clearNavigation();
          return;
        }
        if (
          !frame &&
          (pending ||
            (patch.usage_unit !== undefined &&
              latest.pin_scope !== before.pin_scope))
        )
          throw error;
        saved = await send(latest.revision);
      }
    }
    signal.throwIfAborted();
    if (
      !saved ||
      saved.scope !== scope ||
      !!saved.impersonating !== !!impersonating ||
      (frame && saved.new_console !== patch.new_console)
    )
      throw new Error('Console preferences unavailable.');
    version++;
    // Keep this frame until the next safe navigation after a remote switch.
    if (!frame && saved.new_console !== preferences.new_console) {
      stale = true;
      saved = {
        ...saved,
        new_console: preferences.new_console,
        pins: undefined,
      };
    }
    if (saved.new_console === true && !isNewConsole()) {
      await prepareChoice(saved, signal);
      signal.throwIfAborted();
    }
    preferences = saved;
    if (!isNewConsole()) clearNavigation();
    if (!impersonating) {
      try {
        // Other tabs receive only an invalidation, never a choice or identity.
        localStorage.setItem(CONSOLE_INVALIDATION_KEY, String(Date.now()));
      } catch {
        /* Cross-tab notifications are optional. */
      }
    }
  };
  const result = writes.then(save).finally(() => {
    if (signal.aborted) return;
    optimistic.delete(patch);
    notify();
  });
  writes = result.catch(() => undefined);
  if (preview) notify();
  return result;
}

/** Persist visits, outcome sets and presence bits as one monotone patch. */
export async function revealEntries(
  ids: readonly RevealableEntry[]
): Promise<void> {
  const revealed = [...new Set(ids)].filter(
    (id) => !preferences.revealed.includes(id)
  );
  if (!revealed.length) return;
  if (
    !isNewConsole() ||
    revealed.some((id) => !navigation?.children[id]?.length)
  ) {
    throw new Error('This destination is unavailable.');
  }
  await updateConsolePreferences({ revealed });
}

/** Safe to call from a route listener. False lets a Pin button offer Retry. */
export async function revealEntry(id: string): Promise<boolean> {
  const entry = revealableEntries.find((name) => name === id);
  if (!entry || !isNewConsole() || pending) return false;
  const { signal } = identity;
  try {
    if (!navigation) await loadNavigation();
    if (signal.aborted || !navigation?.children[entry]?.length) return false;
    await revealEntries([entry]);
    return true;
  } catch {
    return false;
  }
}

export function setShowEverything(on: boolean): Promise<void> {
  return updateConsolePreferences({ show_everything: on });
}

/** Pick a readable history host without changing report or classic links. */
export function classicInboxTarget(
  search: string,
  approvalsPath = false
): string | undefined {
  const filters = new URLSearchParams(search);
  if (isReportLink(filters) || filters.get('classic') === '1') return;
  if (
    prepared &&
    (!prepared.profile ||
      !hasPermission(prepared.profile.permissions, 'view_approvals'))
  )
    return approvalsPath ? '/console/inbox' : undefined;
  if (approvalsPath)
    return filters.has('kind') ? undefined : '/console/approvals';
  const kind = filters.get('kind') ?? filters.get('filter');
  const tab = filters.get('state') ?? filters.get('tab');
  if (
    kind !== 'approvals' &&
    !(tab === 'decided' && (!kind || kind === 'questions'))
  )
    return;
  // A bare kind on the old paths means a weekly report. Keep the alias
  // whose classic leaf understands the difference.
  return filters.has('kind')
    ? '/console/inbox/approvals'
    : '/console/approvals';
}

/** These New pages all share Classic Overview, including its setup checks. */
export function isNewHomePage(path: string): boolean {
  return /^\/console\/(delivery|map|plan|start)$/.test(normalizePath(path));
}

/** Only fixed destinations can become a return pointer. Never retain URL credentials. */
function legacyTarget(): string | undefined {
  if (isNewHomePage(location.pathname)) return '/console';
  switch (location.pathname) {
    case '/console/inbox/approvals':
    case '/console/inbox': {
      const filters = new URLSearchParams(location.search);
      if (isReportLink(filters) || filters.get('classic') === '1') return;
      if (location.pathname === '/console/inbox/approvals')
        return classicInboxTarget(location.search, true);
      return (
        classicInboxTarget(location.search) ??
        (filters.has('kind') ? undefined : '/console/attention')
      );
    }
  }
}

/** Preserve the current filters and anchor without forwarding credentials. */
export function consoleRouteSuffix(search: string, hash: string): string {
  for (const suffix of [search, hash.slice(1)]) {
    for (const key of new URLSearchParams(suffix).keys()) {
      if (/token|secret|password|credential|api[_-]?key|^code$/i.test(key))
        return '';
    }
  }
  return search + hash;
}

/** Replace mode assumes the address already names the requested route. */
async function replaceRoute(to: string, signal: AbortSignal): Promise<boolean> {
  const current = location.href;
  const previous = router.location;
  const href = to + consoleRouteSuffix(location.search, location.hash);
  history.replaceState(history.state, '', href);
  try {
    await router.render(href, { history: 'replace' });
  } finally {
    // Restore the original address if a guard cancelled the navigation.
    if (
      !signal.aborted &&
      router.location === previous &&
      location.pathname === to
    )
      history.replaceState(history.state, '', current);
  }
  return !signal.aborted && location.pathname === to;
}

/** Shared pages never navigate. The router runs a departing page's draft guard. */
export async function setNewConsole(on: boolean): Promise<boolean> {
  if (consoleSwitchState() !== 'ready' || on === isNewConsole()) return false;
  const { signal } = identity;
  const from = normalizePath(location.pathname);
  const revision = preferences.revision;
  const to = on
    ? returnTo?.to === from
      ? returnTo.from
      : undefined
    : legacyTarget();
  pending = !on && to === '/console' ? 'overview' : 'switch';
  notify();
  try {
    if (!on && to && !(await replaceRoute(to, signal))) return false;
    const target = router.location;
    try {
      if (!on && preferences.revision !== revision)
        throw new Error('Confirm the current view.');
      await updateConsolePreferences({ new_console: on });
    } catch (error) {
      // Do not move a user who has since left the fallback or changed accounts.
      if (
        !on &&
        to &&
        !signal.aborted &&
        router.location === target &&
        location.pathname === to
      )
        await replaceRoute(from, signal);
      throw error;
    }
    if (signal.aborted) return false;
    // A new-only destination would bounce straight back through the
    // classic route guard before the choice is saved.
    if (on && to && router.location === target && location.pathname === from)
      await replaceRoute(to, signal);
    if (signal.aborted) return false;
    // Roles resolves through the permission-aware parent guard. Offer
    // the return only when it actually reached the classic directory.
    const fallback =
      to ??
      (from === '/console/people/roles'
        ? '/console/settings/users'
        : undefined);
    returnTo =
      !on && fallback && router.location === target
        ? { from, to: fallback }
        : undefined;
    return true;
  } finally {
    if (!signal.aborted) {
      pending = undefined;
      notify();
    }
  }
}

window.addEventListener('auth-change', (event) => {
  // A token refresh is the same person: keep the frame and the snapshot.
  if (isTokenRefresh(event)) return;
  comparison = undefined;
  boot = undefined;
  reset();
  // The router or mounted shell starts the replacement frame with its own
  // identity reads. Only a standalone switch needs a separate refresh.
  if (framesReady && !hadFrame) void loadConsolePreferences();
});
window.addEventListener('storage', (event) => {
  if (event.key === CONSOLE_INVALIDATION_KEY && !preferences.impersonating)
    stale = true;
});
window.addEventListener(LOCATION_CHANGED, (event) => {
  // Back and Forward already moved the history entry. Only canonicalize
  // after the guard committed its Classic destination.
  const target =
    event instanceof CustomEvent && event.detail?.router === router
      ? router.location
      : null;
  if (
    !isNewConsole() &&
    isNewHomePage(location.pathname) &&
    target?.pathname === '/console' &&
    target.route.component === 'dashboard-view'
  )
    history.replaceState(
      history.state,
      '',
      target.pathname + target.search + target.hash
    );
  if (pending) return;
  // The shell remounts a frame-specific leaf at the same address.
  if (returnTo?.to !== location.pathname) returnTo = undefined;
  if (framesReady && stale && !legacyTarget()) void loadConsolePreferences();
});

/**
 * Tests only: mark both frames available and set the person's saved choice
 * synchronously, without a server. Views read it through isNewConsole().
 */
export function setNewConsoleForTest(on: boolean): void {
  testChoice = on;
  framesReady = true;
  preferences = {
    ...preferences,
    scope: preferences.scope || 'test',
    new_console: on,
  };
  notify();
}

/** Tests only: back to the signed-out default (old frame, nothing loaded). */
export function resetConsolePreferencesForTest(): void {
  testChoice = null;
  boot = undefined;
  framesReady = false;
  reset();
}
