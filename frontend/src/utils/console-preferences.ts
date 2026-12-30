/** One in-memory snapshot for the current authenticated console membership. */
import {
  ApiError,
  getFeatures,
  getUserProfile,
  hasConsoleIdentity,
  clearBootAccount,
  getAccountDetails,
  shareBootAccount,
  isTokenRefresh,
  type UserProfile,
  type FeaturesResponse,
} from '../api';
import {
  fetchConsoleNavigation,
  fetchConsolePreferences,
  InvalidConsoleAnswer,
  patchConsolePreferences,
} from '../console-preferences-api';
import { isDelegatedLogin } from './console-auth-identity';
import type { Membership } from '../hierarchy-api';
import { beginOverviewShell } from './overview-bootstrap';
import { approvalStatusParam } from './list-filter-url';
import type { PinDescriptor } from '../console-pins';
import { LOCATION_CHANGED, normalizePath, router } from '../router';
import { isReportLink } from '../weekly-report-routes';
import { hasPermission } from '../permissions';
import { isCapabilityOff } from '../capabilities';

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
  /** Entries this person moved to More. Absent before the server knew it. */
  hidden?: RevealableEntry[];
  show_everything: boolean;
  sections: Partial<Record<ConsoleSection, boolean>>;
  home_tab: 'briefing' | 'map' | null;
  pins?: PinDescriptor[];
  pin_scope?: string | null;
  usage_unit?: 'dollars' | 'tokens' | null;
}
export type ConsolePreferenceUpdate = Partial<
  Omit<
    ConsolePreferences,
    'scope' | 'revision' | 'impersonating' | 'pin_scope' | 'hidden'
  >
> & {
  /** Sparse: true moves an entry to More, false brings it back. */
  hidden?: Partial<Record<RevealableEntry, boolean>>;
};
export interface ConsoleNavigation {
  outcomes?: readonly string[];
  scope: string;
  permission_revision: string;
  preview_access?: boolean;
  /** `personal` when the person cannot set the account up. */
  basis?: 'account' | 'personal';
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
/**
 * How long a direct load waits for the choice when this browser remembers
 * none. The read is one row; ten seconds covers a slow server without leaving
 * a hung one on a loading page. After that the person picks a console.
 */
const FRAME_CHOICE_PATIENCE_MS = 10_000;
const FRAME_CHOICE_RETRY_MS = 300;
/** Waits between checks of a frame opened before its choice was confirmed. */
const CONFIRM_BACKOFF_MS = [2_000, 5_000, 15_000, 60_000];
const CONFIRM_TIMEOUT_MS = 30_000;
/**
 * The last confirmed choice for one person in one account on this browser.
 * It only picks the frame to draw first. The server authorizes every read.
 */
export const CONSOLE_FRAME_HINT_KEY = 'preloop.console.frame';
/**
 * The last sidebar the server allowed one person in one account. It only
 * draws the sidebar until the live answer arrives; `getNavigation` never
 * returns it, so no page, search or write treats it as access.
 */
export const CONSOLE_NAVIGATION_HINT_KEY = 'preloop.console.navigation';
/**
 * The last number on the Inbox badge, for the same person, account and
 * permissions as the sidebar above. It is shown until the live count arrives.
 */
export const CONSOLE_BADGE_HINT_KEY = 'preloop.console.badge';
let frameOwner: { id: string; account: string; access: string } | undefined;
/** New is on screen before its choice was confirmed, so nothing is saved. */
let provisional: 'remembered' | 'visit' | undefined;
let confirming: number | undefined;
let confirmations = 0;
let choiceUnavailable = false;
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
/** An agent page as New left it: Classic adds the session it opens there. */
let agentPage: { path: string; href: string } | undefined;
/** Going back to New at the address this person left it from. */
let returning = false;
const consolePath = /^\/console(?:\/|$)/;
let comparison = consumeClassicComparison();
const visitKey = 'preloop.classic.visit';
let classicScope: string | null = null;
try {
  classicScope = sessionStorage.getItem(visitKey);
} catch {
  // A visit still works in memory when storage is disabled.
}

function rememberVisit(scope: string | null): void {
  classicScope = scope;
  try {
    if (scope) sessionStorage.setItem(visitKey, scope);
    else sessionStorage.removeItem(visitKey);
  } catch {
    // Stay in this document only.
  }
}

export function visitingClassic(): boolean {
  return (
    !!classicScope &&
    preferences.scope === classicScope &&
    preferences.new_console === true &&
    !preferences.impersonating
  );
}
/** Tests only: a choice that a mounted shell's own read cannot overwrite. */
let testChoice: boolean | null = null;

/** Consume the document's flag before the router sees it. A clean reload exits. */
function consumeClassicComparison(): { scope?: string } | undefined {
  const { pathname, search, hash } = location;
  if (!consolePath.test(pathname) || !search) return;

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

/** Restore a consumed comparison flag only for failed route recovery. */
export function consoleRecoveryUrl(): string {
  const { pathname, search, hash } = location;
  const flag =
    comparison && consolePath.test(pathname)
      ? (search ? '&' : '?') + 'ui=classic'
      : '';
  return pathname + search + flag + hash;
}

export function reloadConsoleRoute(): void {
  if (comparison) history.replaceState(history.state, '', consoleRecoveryUrl());
  location.reload();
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
  if (visitingClassic()) return false;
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

/**
 * How the page on screen follows a frame that just changed: not at all when
 * another address opens next, and without asking twice about its edits.
 */
export function framePageChange(): 'moves' | 'agreed' | 'ask' {
  if (returning) return 'moves';
  return pending ? 'agreed' : 'ask';
}

export function getNavigation(): ConsoleNavigation | null {
  return navigation;
}

type NavigationHint = Pick<
  ConsoleNavigation,
  'scope' | 'children' | 'exists' | 'basis' | 'outcomes'
>;
/** The last hint read, with the person, account and permissions it is for. */
let navigationHint:
  { raw: string; owner: typeof frameOwner; mask: NavigationHint } | undefined;

/** The sidebar to draw while the live one loads. Never an authority. */
export function getRememberedNavigation(): NavigationHint | null {
  if (
    !frameOwner ||
    !preferences.scope ||
    preferences.impersonating ||
    !isNewConsole() ||
    isDelegatedLogin()
  )
    return null;
  try {
    const raw = localStorage.getItem(CONSOLE_NAVIGATION_HINT_KEY);
    if (!raw) return null;
    // Each profile read sets a new owner, which checks the hint again.
    if (navigationHint?.raw === raw && navigationHint.owner === frameOwner)
      return navigationHint.mask.scope === preferences.scope
        ? navigationHint.mask
        : null;
    const hint = JSON.parse(raw);
    if (
      hint?.owner !== frameOwner.id ||
      hint.account !== frameOwner.account ||
      hint.access !== frameOwner.access ||
      typeof hint.scope !== 'string' ||
      !hint.children ||
      typeof hint.children !== 'object' ||
      !Object.values(hint.children).every(Array.isArray)
    ) {
      forgetNavigation();
      return null;
    }
    const mask: NavigationHint = {
      scope: hint.scope,
      children: hint.children,
      exists: hint.exists ?? {},
      basis: hint.basis,
      outcomes: Array.isArray(hint.outcomes) ? hint.outcomes : undefined,
    };
    navigationHint = { raw, owner: frameOwner, mask };
    return mask.scope === preferences.scope ? mask : null;
  } catch {
    forgetNavigation();
    return null;
  }
}

function forgetNavigation(): void {
  navigationHint = undefined;
  try {
    localStorage.removeItem(CONSOLE_NAVIGATION_HINT_KEY);
    localStorage.removeItem(CONSOLE_BADGE_HINT_KEY);
  } catch {
    /* The hint is optional. */
  }
}

/** What the Inbox badge last showed. `partial` means "at least". */
export interface InboxBadgeHint {
  waiting: number;
  partial: boolean;
}

/** The badge to draw until the live count arrives. */
export function getRememberedBadge(): InboxBadgeHint | null {
  if (
    !frameOwner ||
    !preferences.scope ||
    preferences.impersonating ||
    !isNewConsole() ||
    isDelegatedLogin()
  )
    return null;
  try {
    const hint = JSON.parse(
      localStorage.getItem(CONSOLE_BADGE_HINT_KEY) ?? 'null'
    );
    return hint?.owner === frameOwner.id &&
      hint.account === frameOwner.account &&
      hint.access === frameOwner.access &&
      hint.scope === preferences.scope &&
      Number.isSafeInteger(hint.waiting) &&
      hint.waiting >= 0
      ? { waiting: hint.waiting, partial: hint.partial === true }
      : null;
  } catch {
    return null;
  }
}

/** Keep a number the server counted for this person in this account. */
export function rememberBadge({ waiting, partial }: InboxBadgeHint): void {
  if (
    !frameOwner ||
    !preferences.scope ||
    preferences.impersonating ||
    isDelegatedLogin()
  )
    return;
  try {
    localStorage.setItem(
      CONSOLE_BADGE_HINT_KEY,
      JSON.stringify({
        owner: frameOwner.id,
        account: frameOwner.account,
        access: frameOwner.access,
        scope: preferences.scope,
        waiting,
        partial,
      })
    );
  } catch {
    /* The hint is optional. */
  }
}

/** The live count was refused or failed: an old number would mislead. */
export function forgetBadge(): void {
  try {
    localStorage.removeItem(CONSOLE_BADGE_HINT_KEY);
  } catch {
    /* The hint is optional. */
  }
}

/** Entry names only, for this person, account and set of permissions. */
function rememberNavigation(mask: ConsoleNavigation): void {
  if (!frameOwner || preferences.impersonating || isDelegatedLogin()) return;
  try {
    const hint = JSON.stringify({
      owner: frameOwner.id,
      account: frameOwner.account,
      access: frameOwner.access,
      scope: mask.scope,
      children: mask.children,
      exists: mask.exists,
      basis: mask.basis,
      outcomes: mask.outcomes,
    });
    if (localStorage.getItem(CONSOLE_NAVIGATION_HINT_KEY) !== hint)
      localStorage.setItem(CONSOLE_NAVIGATION_HINT_KEY, hint);
  } catch {
    /* The hint is optional. */
  }
}

export function consoleSwitchState():
  'hidden' | 'loading' | 'ready' | 'saving' {
  if (comparison || !framesReady) return 'hidden';
  if (provisional) return 'loading';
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

function notify(change: PreferenceChange = 'preferences'): void {
  listeners.forEach((listener) => listener(change));
}

function clearNavigation(): void {
  clearBootAccount();
  navigation = null;
  accessReadAt = 0;
  projecting = initialMask = undefined;
}

function reset(change: PreferenceChange = 'reset'): void {
  choiceUnavailable = false;
  provisional = undefined;
  window.clearTimeout(confirming);
  confirmations = 0;
  prepared = undefined;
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
  notify(change);
}

interface ConsoleFrame {
  profile: UserProfile | null;
  profileDenied: boolean;
  choiceUnavailable?: boolean;
  features: FeaturesResponse | null;
  accountName: string;
  memberships?: Membership[] | null;
  /** The new frame's account label, still loading. No page waits for it. */
  label?: Promise<Pick<ConsoleFrame, 'accountName' | 'memberships'>>;
}

/** Share one membership check between the router and shell. */
async function readFrame(): Promise<ConsoleFrame> {
  const { signal } = identity;
  let profileDenied = false;
  const [user, features] = await Promise.all([
    getUserProfile().catch((error: unknown) => {
      profileDenied = error instanceof ApiError && error.status === 403;
      return null;
    }),
    getFeatures().catch(() => null),
  ]);
  const profile = user?.enroll_only || hasConsoleIdentity(user) ? user : null;
  if (signal.aborted || !profile || profile.enroll_only)
    return { profile, profileDenied, features, accountName: '' };

  // The Overview manifest includes private rows. Classic still needs it,
  // but only after verifying membership, alongside the passive choice read.
  beginOverviewShell();
  frameOwner = {
    id: profile.id,
    account: profile.account_id,
    // A changed permission set never meets the sidebar of the old one.
    access: JSON.stringify(profile.permissions?.slice().sort() ?? null),
  };
  await setConsoleFramesAvailable(true);
  if (choiceUnavailable)
    return {
      profile: null,
      profileDenied: false,
      choiceUnavailable: true,
      features,
      accountName: '',
    };
  if (signal.aborted || !isNewConsole())
    return { profile, profileDenied, features, accountName: '' };

  // Hand the first read to loadNavigation even if it settles before the
  // account label. The shell still handles denial and checks the scope.
  if (!projecting && !initialMask) {
    initialMask = fetchConsoleNavigation(signal);
    void initialMask.catch(() => undefined);
  }
  const label = readFrameAccount(
    profile.account_id,
    features?.features?.multi_account === true,
    profile
  );
  return { profile, profileDenied, features, accountName: '', label };
}

/**
 * Resolve the new frame's label on direct entry or an in-place opt-in.
 *
 * `memberships` is null when there is nothing to choose from, and undefined
 * when the read failed: the shell then asks again instead of saying "none".
 */
export async function readFrameAccount(
  accountId: string,
  multiAccount: boolean,
  profile?: UserProfile
): Promise<Pick<ConsoleFrame, 'accountName' | 'memberships'>> {
  const account = getAccountDetails({ passive: true }).catch(() => null);
  if (profile) shareBootAccount(profile, account);
  // A membership label can differ from the organization name. Warm the
  // optional control and pass its single authorized read into the first render.
  let memberships: Membership[] | null | undefined;
  if (multiAccount) {
    const [rows, control] = await Promise.all([
      import('../hierarchy-api')
        .then((api) => api.getMemberships())
        .catch((error: unknown) => (isCapabilityOff(error) ? [] : undefined)),
      import('../views/authed/hierarchy/account-switcher').catch(() => null),
    ]);
    if (rows && control)
      memberships = rows.some((row) => row.account_id === accountId)
        ? rows
        : null;
  }
  const details = memberships ? null : await account;
  const memberName = memberships?.find(
    (row) => row.account_id === accountId
  )?.account_name;
  const name =
    details?.id === accountId && typeof details.organization_name === 'string'
      ? details.organization_name.trim()
      : undefined;
  return {
    memberships,
    accountName: memberName || name || 'Account',
  };
}

let boot: Promise<ConsoleFrame> | undefined;
let prepared: ConsoleFrame | undefined;

/** Let the shell publish the router's resolved scope before children connect. */
export function preparedConsoleFrame(): ConsoleFrame | undefined {
  return stale ? undefined : prepared;
}

/** A deliberate retry replaces the failed boot without changing the saved frame. */
export function invalidateConsoleFrame(): void {
  boot = prepared = initialMask = undefined;
}

/** Resolve once per identity. Discard a superseded read even if fetch ignored abort. */
export async function prepareConsoleFrame(): Promise<ConsoleFrame | null> {
  const attempt = (boot ??= readFrame());
  const data = await attempt;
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

type FrameHint = Pick<
  ConsolePreferences,
  'scope' | 'revealed' | 'hidden' | 'show_everything'
>;

/** New, when this same person last had it confirmed in this account. */
function rememberedFrame(): FrameHint | undefined {
  if (!frameOwner || isDelegatedLogin()) return;
  try {
    const hint = JSON.parse(localStorage.getItem(CONSOLE_FRAME_HINT_KEY) ?? '');
    if (
      hint?.owner !== frameOwner.id ||
      hint.account !== frameOwner.account ||
      hint.new !== true ||
      hint.scope === classicScope ||
      typeof hint.scope !== 'string' ||
      !hint.scope.trim()
    )
      return;
    const entries = (value: unknown): RevealableEntry[] =>
      revealableEntries.filter(
        (id) => Array.isArray(value) && value.includes(id)
      );
    return {
      scope: hint.scope,
      revealed: entries(hint.revealed),
      hidden: entries(hint.hidden),
      show_everything: hint.show_everything === true,
    };
  } catch {
    return;
  }
}

function forgetFrame(): void {
  forgetNavigation();
  try {
    localStorage.removeItem(CONSOLE_FRAME_HINT_KEY);
  } catch {
    /* The hint is optional. */
  }
}

/** Keep a confirmed New. Anything else leaves nothing to inherit. */
function rememberFrame(saved: ConsolePreferences | null): void {
  if (!frameOwner || saved?.impersonating || isDelegatedLogin()) return;
  if (saved?.new_console !== true) return forgetFrame();
  try {
    // Which sidebar entries show, never the names of a person's pinned views.
    const hint = JSON.stringify({
      owner: frameOwner.id,
      account: frameOwner.account,
      new: true,
      scope: saved.scope,
      revealed: saved.revealed,
      hidden: saved.hidden,
      show_everything: saved.show_everything,
    });
    if (localStorage.getItem(CONSOLE_FRAME_HINT_KEY) === hint) return;
    localStorage.setItem(CONSOLE_FRAME_HINT_KEY, hint);
  } catch {
    /* The hint is optional. */
  }
}

/**
 * The answer about a frame that is already on screen. It never swaps the
 * frame under the person: a saved Classic applies at the next navigation.
 */
function confirmFrame(data: ConsolePreferences | null): void {
  const visit = provisional === 'visit';
  provisional = undefined;
  confirmations = 0;
  rememberFrame(data);
  if (data?.new_console === true) {
    preferences = data;
    stale = false;
  } else {
    // Opened by hand after a failed read: that choice lasts for this visit.
    stale = !visit || !data;
    if (data) preferences = { ...data, new_console: true, pins: undefined };
  }
  version++;
}

/** Ask again later. The person keeps working in the frame they have. */
function confirmLater(): void {
  window.clearTimeout(confirming);
  const wait =
    CONFIRM_BACKOFF_MS[
      Math.min(confirmations++, CONFIRM_BACKOFF_MS.length - 1)
    ];
  confirming = window.setTimeout(() => void loadConsolePreferences(), wait);
}

/**
 * Open New although its saved choice could not be read. Nothing is saved or
 * remembered, and access is still checked: the sidebar read names the scope.
 */
export async function openNewForVisit(): Promise<boolean> {
  if (!framesReady || comparison || provisional || isNewConsole()) return false;
  const { signal } = identity;
  const mask = await fetchConsoleNavigation(signal).catch(() => null);
  if (signal.aborted || !mask) return false;
  startNew({ ...defaults, scope: mask.scope }, 'visit');
  return true;
}

function startNew(from: ConsolePreferences, kind: typeof provisional): void {
  preferences = { ...from, new_console: true };
  provisional = kind;
  choiceUnavailable = false;
  initialViews = location.pathname + location.search;
  version++;
}

/** Read the choice, retrying once after a transient failure. */
async function readChoiceWithRetry(
  signal: AbortSignal
): Promise<ConsolePreferences | null> {
  try {
    return await fetchConsolePreferences(signal);
  } catch (error) {
    if (
      signal.aborted ||
      error instanceof InvalidConsoleAnswer ||
      (error instanceof ApiError && [401, 403].includes(error.status))
    )
      throw error;
    await new Promise((resolve) =>
      window.setTimeout(resolve, FRAME_CHOICE_RETRY_MS)
    );
    signal.throwIfAborted();
    return fetchConsolePreferences(signal);
  }
}

/**
 * Learn which console this person chose.
 *
 * A remembered New opens at once and is confirmed in the background. With
 * nothing remembered the load waits, retries once, and then lets the person
 * pick, so a slow read never turns New into Classic by itself. An account
 * without the preference service, or without access to it, gets Classic.
 */
export function loadConsolePreferences(
  change: 'preferences' | 'navigation' = 'preferences'
): Promise<void> {
  if (reading) return reading;
  if (!localStorage.getItem('accessToken')) {
    comparison = undefined;
    if (preferences.scope) reset();
    return Promise.resolve();
  }
  if (!prepared && !comparison && !provisional) {
    // A reload of the frame alone starts from the choice already confirmed.
    const known = preferences.scope
      ? isNewConsole() && !stale && preferences
      : rememberedFrame();
    if (known) startNew({ ...defaults, ...known }, 'remembered');
  }
  const { signal } = identity;
  const start = version;
  const unconfirmed = !!provisional;
  // Bound boot and Classic invalidations. Only a mounted new frame can
  // retain its choice through a transient refresh failure.
  const needsChoice = !unconfirmed && (!prepared || !isNewConsole());
  const patient = needsChoice && !prepared && !comparison;
  choiceUnavailable = false;
  let timer: number | undefined;
  const choice = patient
    ? readChoiceWithRetry(signal)
    : fetchConsolePreferences(signal);
  const limit = patient
    ? FRAME_CHOICE_PATIENCE_MS
    : unconfirmed
      ? CONFIRM_TIMEOUT_MS
      : FRAME_CHOICE_TIMEOUT_MS;
  const result =
    needsChoice || unconfirmed
      ? Promise.race([
          choice,
          new Promise<never>((_, reject) => {
            timer = window.setTimeout(
              () => reject(new Error('Console preference read timed out.')),
              limit
            );
          }),
        ])
      : choice;
  const settled = result
    .then((data) => {
      if (signal.aborted || start !== version) return;
      if (
        typeof data?.scope !== 'string' ||
        !data.scope.trim() ||
        typeof data.revision !== 'string' ||
        !data.revision.trim() ||
        (data.new_console !== null && typeof data.new_console !== 'boolean')
      ) {
        if (data !== null && (needsChoice || unconfirmed))
          throw new InvalidConsoleAnswer('Invalid console preferences.');
        // This server or account has no New console to come back to.
        rememberFrame(null);
        if (unconfirmed) confirmFrame(null);
        else reset('preferences');
        return;
      }
      if (
        classicScope &&
        (data.scope !== classicScope || !data.new_console || data.impersonating)
      )
        rememberVisit(null);
      // Remember the first scope even across an unavailable preference read.
      if (comparison) {
        comparison.scope ??= data.scope;
        if (comparison.scope !== data.scope) comparison = undefined;
      }
      if (
        (preferences.scope && preferences.scope !== data.scope) ||
        (unconfirmed && data.impersonating)
      ) {
        forgetFrame();
        reset();
        preferences = data;
        notify();
        return;
      }
      if (unconfirmed) {
        confirmFrame(data);
        return;
      }
      if (!preferences.scope)
        initialViews = location.pathname + location.search;
      if (!data.impersonating || preferences.scope !== data.scope)
        preferences = data;
      rememberFrame(data);
      if (!isNewConsole()) clearNavigation();
      stale = false;
      version++;
    })
    .catch((error: unknown) => {
      if (signal.aborted || start !== version) return;
      const status = error instanceof ApiError ? error.status : undefined;
      if (status === 401) {
        forgetNavigation();
        comparison = undefined;
        reset();
      } else if (needsChoice || status === 403) {
        if (status === 403) rememberFrame(null);
        reset('preferences');
        choiceUnavailable =
          patient && status !== 403 && !(error instanceof InvalidConsoleAnswer);
      } else if (unconfirmed) confirmLater();
    })
    .finally(() => {
      window.clearTimeout(timer);
      if (!signal.aborted) {
        reading = undefined;
        notify(change);
      }
    });
  reading = settled;
  notify();
  // The frame is known. Nothing waits for the confirmation.
  return unconfirmed ? Promise.resolve() : settled;
}

/** A write needs the confirmed revision. Wait for the read under way. */
async function confirmed(): Promise<void> {
  while (provisional && reading) await reading;
}

/** Least time between two reads of the person's access from `confirmAccess`. */
export const ACCESS_FRESH_MS = 10_000;
let accessReadAt = 0;

/**
 * Read the person's access again, so that the next page matches it. Returns
 * nothing when there is nothing to wait for. A failed read changes nothing.
 */
export function confirmAccess(): Promise<void> | undefined {
  if (
    !isNewConsole() ||
    !navigation ||
    Date.now() - accessReadAt < ACCESS_FRESH_MS
  )
    return undefined;
  return loadNavigation().then(
    () => undefined,
    () => undefined
  );
}

/** Refresh the authorized mask without replacing a valid hit on a transient error. */
export function loadNavigation(): Promise<ConsoleNavigation | null> {
  if (projecting) return projecting;
  if (!isNewConsole()) return Promise.resolve(null);
  const { signal } = identity;
  const read = initialMask ?? fetchConsoleNavigation(signal);
  initialMask = undefined;
  const attempt: Promise<ConsoleNavigation | null> = read
    .then((data) => {
      if (signal.aborted || projecting !== attempt || !isNewConsole())
        return null;
      if (!data || data.scope !== preferences.scope) {
        forgetFrame();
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
      accessReadAt = Date.now();
      rememberNavigation(data);
      notify();
      return data;
    })
    .catch((error: unknown) => {
      if (signal.aborted || projecting !== attempt) return null;
      if (error instanceof ApiError && [401, 403].includes(error.status)) {
        forgetNavigation();
        reset();
      }
      throw error;
    })
    .finally(() => {
      if (projecting === attempt) projecting = undefined;
    });
  projecting = attempt;
  return attempt;
}

function merge(
  base: ConsolePreferences,
  patch: ConsolePreferenceUpdate
): ConsolePreferences {
  const hidden = new Set(base.hidden ?? []);
  for (const [id, hide] of Object.entries(patch.hidden ?? {}) as [
    RevealableEntry,
    boolean,
  ][])
    if (hide) hidden.add(id);
    else hidden.delete(id);
  return {
    ...base,
    ...patch,
    sections: { ...base.sections, ...patch.sections },
    revealed: [...new Set([...base.revealed, ...(patch.revealed ?? [])])],
    hidden: [...hidden].sort(),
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
  const lifetime = identity.signal;
  // A page opened from a remembered choice shares the read that confirms it.
  if (provisional) {
    await confirmed();
    return (
      !provisional &&
      !lifetime.aborted &&
      !signal.aborted &&
      !stale &&
      preferences.scope === scope &&
      !preferences.impersonating &&
      Array.isArray(preferences.pins)
    );
  }
  const start = version;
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
  const preview =
    patch.revealed || patch.hidden || patch.show_everything !== undefined;
  if (preview) optimistic.add(patch);
  const early = !!provisional;
  const save = async (): Promise<void> => {
    if (early) await confirmed();
    signal.throwIfAborted();
    if (provisional) throw new Error('Console preferences unavailable.');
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
    preferences = saved;
    if (!impersonating) rememberFrame(saved);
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
    // Pinning an entry the person moved to More brings it back in one write.
    if (getConsolePreferences().hidden?.includes(entry))
      await updateConsolePreferences({
        revealed: [entry],
        hidden: { [entry]: false },
      });
    else await revealEntries([entry]);
    return true;
  } catch {
    return false;
  }
}

/**
 * Move a shown entry to More, or undo that. Only the person changes it, and
 * never while acting as someone else.
 */
export async function moveToMore(id: string, hide = true): Promise<boolean> {
  const entry = revealableEntries.find((name) => name === id);
  if (!entry || !isNewConsole() || pending) return false;
  if (preferences.impersonating) return false;
  try {
    await updateConsolePreferences({ hidden: { [entry]: hide } });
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
  const suffix = consoleRouteSuffix(location.search, location.hash);
  let href = to + suffix;
  const approvals = ['/console/approvals', '/console/inbox/approvals'];
  if (
    suffix &&
    approvals.includes(to) &&
    approvals.includes(location.pathname)
  ) {
    // Translate the live tab on a switch. Never retain search terms in returnTo.
    const params = new URLSearchParams(location.search);
    const target = new URL(to, current);
    const keys = ['status', 'tool', 'q', 'range', 'item'];
    for (const key of keys) {
      const value =
        key === 'status' ? approvalStatusParam(params) : params.get(key);
      if (value !== null) target.searchParams.set(key, value);
    }
    if (
      [...params.keys()].every((key) => [...keys, 'state', 'tab'].includes(key))
    )
      target.hash = location.hash;
    href = target.pathname + target.search + target.hash;
  }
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
export async function setNewConsole(
  on: boolean,
  visit = false
): Promise<boolean> {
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
  returning = on && !!to;
  notify();
  try {
    if (!on && to && !(await replaceRoute(to, signal))) return false;
    // The page is built again in the other frame. Unsaved edits are asked
    // about first, so staying with them also keeps the console.
    if (!to && !(await router.mayRebuild())) return false;
    if (signal.aborted) return false;
    const target = router.location;
    const here = location.pathname + location.search + location.hash;
    const suffix = consoleRouteSuffix(location.search, location.hash);
    const agent = !to && /^\/console\/agents\/[^/]+$/.test(from);
    if (on && agent && agentPage?.path === from)
      history.replaceState(history.state, '', agentPage.href);
    try {
      if (!on && preferences.revision !== revision)
        throw new Error('Confirm the current view.');
      if ((!on && visit) || (on && visitingClassic())) {
        rememberVisit(on ? null : preferences.scope);
        notify();
      } else {
        await updateConsolePreferences({ new_console: on });
      }
    } catch (error) {
      if (agent && location.pathname === from)
        history.replaceState(history.state, '', here);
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
    returnTo =
      !on && to && router.location === target ? { from, to } : undefined;
    agentPage = !on && agent ? { path: from, href: from + suffix } : undefined;
    return true;
  } finally {
    returning = false;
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
  rememberVisit(null);
  boot = undefined;
  frameOwner = undefined;
  // Signing out leaves nothing on this browser for the next person.
  if (!localStorage.getItem('accessToken')) forgetFrame();
  // Another login or account starts from its own live sidebar.
  forgetNavigation();
  reset();
  // The shell will read the next person's choice after verifying membership.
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
  // Replacing a frame-specific leaf at the same address keeps the return path.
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
  rememberVisit(null);
  testChoice = null;
  boot = undefined;
  frameOwner = undefined;
  framesReady = false;
  reset();
}
