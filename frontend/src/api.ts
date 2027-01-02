import { INTERNAL_ADDRESS } from './utils/internal-address';
import { noteEdition } from './utils/run-location';
import { requestStarted } from './utils/after-page-reads';
import { GovernanceStaleError } from './utils/governance-change';
import { setBuiltinPrefix } from './utils/tool-label';
import {
  getConsoleAuthIdentity,
  getConsoleReaderIdentity,
} from './utils/console-auth-identity';
import { measureSession } from './utils/session-timing';
import type { RunnerDiscoveryStatus } from './utils/discovery-freshness';
import {
  readOverviewInput,
  invalidateOverviewLoads,
} from './utils/overview-bootstrap';
import { REST_API_PREFIX } from './api-path';
import { currentConsoleSession } from './console-session';
import { resetConsoleSnapshotScopes } from './utils/console-snapshot';
import type { FlowPrecheck, PrecheckEvaluation } from './utils/flow-precheck';
import type { ContinuationReceipt, ContinueWith } from './utils/continuation';
import { LitElement } from 'lit';
import { ownerConsentRequest } from './utils/owner-consent-request';
import { withSafeIcon } from './utils/icon-name';
import { LOCATION_CHANGED, Router } from './router';
import { isRefusedRead, retryRefusedRead } from './utils/read-retry';
import { DEFAULT_SIMILARITY_THRESHOLD } from './config';
import { PermissionError, permissionErrorFromResponse } from './permissions';
import { ATTENTION_SUMMARY_STORAGE_KEY } from './utils/attention-summary';
import { historyUnavailableError } from './utils/history-window';
import {
  rememberLostSession,
  rememberSessionEnd,
  sessionEndPending,
} from './services/session-end-notice';
import {
  dropAllDrafts,
  dropForeignDrafts,
  openFormAddress,
} from './services/form-drafts';
import { memberLimitMessage } from './services/plan-limit';
import type {
  ApprovalBypass,
  ApprovalBypassMode,
  ApprovalBypassStatus,
  KillSwitchScope,
  KillSwitchStatus,
  FetchIssuesListParams,
  SearchIssuesParams,
  SearchIssuesResponse,
  ApiKey,
  Project,
  RepositoryBinding,
  Organization,
  Issue,
  IssueListItem,
  IssueListResponse,
  PullRequestListResponse,
  DuplicatePair,
  DuplicatesResponse,
  IssueComplianceResult,
  CompliancePromptMetadata,
  ComplianceSuggestion,
  DependencyPair,
  DependencyResponse,
  FlowGatewayEventsResponse,
  FlowGatewayEvent,
  AccountManagedAgentListResponse,
  AgentControlCommandRequest,
  AgentControlCommandResponse,
  AgentControlReceipt,
  OperatorNote,
  OperatorNoteCreateRequest,
  OperatorNoteList,
  OperatorNoteSessionTargets,
  AgentControlVoiceTranscriptRequest,
  ManagedAgentDetailResponse,
  ManagedAgentPrivateServers,
  ManagedAgentSummary,
  ManagedAgentModelBindingSummary,
  ManagedAgentUpdateRequest,
  AccountGovernanceDefaults,
  AccountGovernanceDefaultsResponse,
  ConnectionNoteResponse,
  SubjectGovernanceConfig,
  SubjectGovernanceResponse,
  FlowGovernanceResponse,
  AccountGatewayUsageSearchResponse,
  AccountRuntimeSessionDetailResponse,
  AccountRuntimeSessionListResponse,
  SessionSearchMode,
  SessionSearchResponse,
  RuntimeSessionSummary,
  DeletedKeyInUse,
  RuntimeSessionEndEffect,
  RuntimeSessionUpdateRequest,
  RuntimeSessionActivityListResponse,
  ArtifactSearchResponse,
  RuntimeSessionArtifactDescriptor,
  RuntimeSessionArtifactListResponse,
  RuntimeSessionRequestListResponse,
  RuntimeSessionSummaryInsight,
  SimilarSessionsParams,
  SimilarSessionsResponse,
  RuntimeSessionInteractionSummary,
  RuntimeSessionOptimizationJobStatusResponse,
  RuntimeSessionOptimizationJobSubmitResponse,
  RuntimeSessionOptimizationResponse,
  RuntimeSessionReplayResponse,
  RuntimeSessionOptimizationActionSpec,
  RuntimeSessionOptimizationAppliedAction,
  RuntimeSessionOptimizationActionListResponse,
  ToolOutputFilter,
  ToolOutputFilterListResponse,
  ToolOutputFilterCreateRequest,
  AccountGatewayUsageSummaryResponse,
  AccountRateLimitReportResponse,
  FlowGatewayUsageSummaryResponse,
  AIModelGatewayUsageSummaryResponse,
  AIModelsOverviewResponse,
  AIModelsUsageOverviewResponse,
  ApiKeyGatewayUsageSummaryResponse,
  AIModelRuntimeSessionListResponse,
  AIModelFlowLink,
  AIModelUsedByResponse,
  FlowModelHealth,
  AIModelGatewayUsageSearchResponse,
  AIModel,
  CostAnalyticsSummaryResponse,
  CostHealthResponse,
  CostReconciliationResponse,
  CopilotConnection,
  CopilotConnectionUpsert,
  CopilotUsageSummary,
  AnthropicConnection,
  AnthropicConnectionUpsert,
  AnthropicUsageSummary,
  ProviderBillingConnection,
  RepriceResponse,
  RepriceJobStatus,
  ToolUsageStatsResponse,
  AIModelPriceQuote,
  AIModelPricingResponse,
  ModelPriceOverride,
  ModelPriceOverrideCreate,
  ModelPriceOverrideUpdate,
  SpeechToTextResponse,
  TextToSpeechRequest,
  ApprovalDecisionOptions,
  WebhookCatalogue,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEndpointCreated,
  GatewayUsageByDay,
} from './types';

// Global refresh promise to prevent concurrent refresh requests
interface RefreshResult {
  token: string | null;
  // True when the refresh token was definitively rejected (401/403) and the
  // session is over. False for transient failures (5xx, network) where the
  // session must be preserved so a deploy blip does not log the user out.
  terminal: boolean;
}
let refreshPromise: {
  current: () => boolean;
  request: Promise<RefreshResult>;
} | null = null;
let sessionEpoch = 0;

// Short-TTL in-memory caches with single-flight dedupe for hot auth/bootstrap
// endpoints. Invalidated on logout / auth-change so navigations reuse results
// without serving stale identity or feature flags across sessions.
const FEATURES_CACHE_TTL_MS = 45_000;
const USER_PROFILE_CACHE_TTL_MS = 45_000;

type TimedCacheEntry<T> = {
  data: T;
  expiresAt: number;
};

let featuresCache: TimedCacheEntry<FeaturesResponse> | null = null;
let featuresInflight: Promise<FeaturesResponse> | null = null;
let featuresEpoch = 0;
interface ProfileEntry extends TimedCacheEntry<UserProfile> {
  bootAccount?: {
    pathname: string;
    details: Promise<AccountOrganization | null>;
  };
}
let userProfileCache: ProfileEntry | null = null;
let userProfileInflight: Promise<UserProfile> | null = null;
let userProfileEpoch = 0;
let userProfileIdentity: string | null = null;
const profileReaders = new Set<(profile: UserProfile) => void>();

/** Observe accepted profile replies without starting another read or retry. */
export function onUserProfileRead(
  reader: (profile: UserProfile) => void
): () => void {
  profileReaders.add(reader);
  return () => profileReaders.delete(reader);
}

/** Only the current login's unexpired result can update a mounted reader. */
export function currentUserProfile(): UserProfile | null {
  return userProfileCache &&
    userProfileCache.expiresAt > Date.now() &&
    userProfileIdentity &&
    userProfileIdentity === getConsoleReaderIdentity()
    ? userProfileCache.data
    : null;
}

/**
 * GETs that are in the air right now, keyed by URL.
 *
 * Two components asking the same endpoint for the same thing in the same
 * moment (the Overview and the activity feed both wanting `/api/v1/users`,
 * a card and the attention loader both wanting the budget policies) is one
 * question, not two. The second caller joins the first request and gets a
 * clone of its response; nothing is remembered once it settles, so this is a
 * coalescer, not a cache, and no caller can ever read a stale body.
 */
const inFlightGets = new Map<
  string,
  {
    token: string | null;
    profileScope?: UserProfile | number;
    page: ReadPage;
    request: Promise<Response>;
  }
>();

/** The page that last asked for a read. Null: the console frame did. */
interface ReadPage {
  path: string | null;
}

/**
 * Drop the cached profile, and nothing else.
 *
 * `invalidateApiCaches` is the sign-out broom: it also clears features and a
 * list of sessionStorage keys, which is far more than a caller who changed
 * one field on the user wants to pay for. This is for exactly that case, so
 * the next read of the profile agrees with the server.
 */
export function invalidateUserProfileCache(): void {
  userProfileIdentity = null;
  userProfileCache = null;
  userProfileInflight = null;
  userProfileEpoch += 1;
  inFlightGets.delete(coalesceKey(REST_API_PREFIX + '/auth/users/me'));
  inFlightGets.delete(coalesceKey(REST_API_PREFIX + '/auth/users/me', true));
}

/**
 * Module stores outside this file that hold account data register here, so
 * the sign-out broom reaches them without this file importing each one.
 */
type ApiCacheReset = (reason?: 'refresh') => void;
const apiCacheResetHooks = new Set<ApiCacheReset>();

export function onApiCachesInvalidated(reset: ApiCacheReset): () => void {
  apiCacheResetHooks.add(reset);
  return () => {
    apiCacheResetHooks.delete(reset);
  };
}

/** An open window keeps taking traffic: its cost reads live a minute. */
export const COST_OPEN_WINDOW_TTL_MS = 60_000;
/**
 * A window that ended this long ago is closed: no new traffic lands in it,
 * so its cost reads live as long as the server keeps them (six hours). A
 * reprice, backfill or import elsewhere bumps the server's revision; this tab
 * sees it on the next read after the cache clears, which happens on any write
 * in this tab and whenever the tab becomes visible again.
 */
export const COST_CLOSED_WINDOW_GRACE_MS = 60 * 60_000;
export const COST_CLOSED_WINDOW_TTL_MS = 6 * 60 * 60_000;

const costReadCache = new Map<
  string,
  { expiresAt: number; value: Promise<unknown>; fetchedAt?: number }
>();

export function clearCostReadCache(): void {
  costReadCache.clear();
}

/** When the answer cached for `url` was fetched, if it is cached. */
export function costReadFetchedAt(url: string): number | undefined {
  return costReadCache.get(url)?.fetchedAt;
}

if (typeof document !== 'undefined') {
  // Coming back to a tab may follow an import or reprice elsewhere.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') clearCostReadCache();
  });
}

/**
 * Share one cost read per URL. Closed windows live for
 * COST_CLOSED_WINDOW_TTL_MS, the current period for COST_OPEN_WINDOW_TTL_MS.
 * Failures are never kept. Callers get their own copy of the answer.
 */
export async function cachedCostRead<T>(
  url: string,
  endDate: string | undefined,
  read: () => Promise<T>,
  now: number = Date.now()
): Promise<T> {
  const hit = costReadCache.get(url);
  if (hit && hit.expiresAt > now) {
    return structuredClone(await (hit.value as Promise<T>));
  }
  const end = endDate ? Date.parse(endDate) : NaN;
  const closed =
    Number.isFinite(end) && end <= now - COST_CLOSED_WINDOW_GRACE_MS;
  const value = read();
  const entry: {
    expiresAt: number;
    value: Promise<unknown>;
    fetchedAt?: number;
  } = {
    expiresAt:
      now + (closed ? COST_CLOSED_WINDOW_TTL_MS : COST_OPEN_WINDOW_TTL_MS),
    value: value as Promise<unknown>,
  };
  costReadCache.set(url, entry);
  try {
    const result = await value;
    entry.fetchedAt ??= Date.now();
    return structuredClone(result);
  } catch (error) {
    if (costReadCache.get(url) === entry) costReadCache.delete(url);
    throw error;
  }
}

export function invalidateApiCaches(reason?: 'refresh'): void {
  if (reason !== 'refresh') {
    setBuiltinPrefix(false);
    dropForeignDrafts();
  }
  resetConsoleSnapshotScopes();
  for (const reset of apiCacheResetHooks) reset(reason);
  clearCostReadCache();
  featuresCache = null;
  featuresInflight = null;
  featuresEpoch += 1;
  userProfileIdentity = null;
  userProfileCache = null;
  userProfileInflight = null;
  userProfileEpoch += 1;
  // Whose plan question is settled is a fact about one person; signing out
  // and back in as somebody else must not inherit it.
  planChoiceSettled = null;
  invalidateUsageNudges();
  // Drop coalesced GETs so a later caller cannot join a response that started
  // under a previous session or fetch stub.
  inFlightGets.clear();
  invalidateOverviewLoads();
  if (typeof sessionStorage !== 'undefined') {
    try {
      // A renewal during the return lookup still needs the draft so the
      // new profile can verify its account, membership and invite permission.
      if (reason !== 'refresh') sessionStorage.removeItem('invitationCheckout');
      sessionStorage.removeItem('preloop.agents.gateway_summary.v1');
      // The bell reads these counts from sessionStorage, which survives the
      // full page navigation sign-out does, so without this the next account
      // could be told the previous account's attention counts.
      sessionStorage.removeItem(ATTENTION_SUMMARY_STORAGE_KEY);
      for (let i = sessionStorage.length - 1; i >= 0; i -= 1) {
        const key = sessionStorage.key(i);
        if (key?.startsWith('preloop.cost.previous_summary.v1:')) {
          sessionStorage.removeItem(key);
        }
      }
    } catch {
      // ignore storage errors
    }
  }
}

/** The `sub` claim of an access token, or null when absent or unreadable. */
export function tokenSubject(token: string | null | undefined): string | null {
  const part = token?.split('.')[1];
  if (!part) return null;
  try {
    const json = atob(part.replace(/-/g, '+').replace(/_/g, '/'));
    const sub = (JSON.parse(json) as { sub?: unknown }).sub;
    return typeof sub === 'string' && sub ? sub : null;
  } catch {
    return null;
  }
}

/**
 * True for an `auth-change` that only renewed the same person's token.
 * Sign-in, sign-out and another identity are not refreshes.
 */
export function isTokenRefresh(event: Event): boolean {
  return (
    (event as CustomEvent<{ reason?: string } | undefined>).detail?.reason ===
    'refresh'
  );
}

/** A renewal can retain a UI session only for the same recognized membership. */
export function sameTokenMembership(
  previous: string | null,
  next: string | null
): boolean {
  return (
    tokenSubject(previous) !== null &&
    tokenSubject(next) !== null &&
    getConsoleAuthIdentity(previous) === getConsoleAuthIdentity(next)
  );
}

function notifyTokenChange(previous: string | null, next: string | null): void {
  const refresh = sameTokenMembership(previous, next);
  window.dispatchEvent(
    new CustomEvent('auth-change', {
      bubbles: true,
      composed: true,
      detail: refresh ? { reason: 'refresh' } : undefined,
    })
  );
}

if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    // Notify the app when the accessToken is changed by another tab
    if (event.key === 'accessToken' || event.key === null) {
      notifyTokenChange(event.oldValue, event.newValue);
    }
  });
  window.addEventListener('auth-change', (event) => {
    if (!isTokenRefresh(event)) {
      sessionEpoch++;
      refreshPromise = null;
    }
    invalidateApiCaches(isTokenRefresh(event) ? 'refresh' : undefined);
  });
  // A plan change moves every limit the nudges measure.
  window.addEventListener('billing-subscription-changed', () => {
    invalidateUsageNudges();
  });
}

export function extractErrorMessage(
  errorData: any,
  defaultMessage: string
): string {
  // OpenAI-error-shaped bodies from the gateway:
  // { "error": { "message": ..., "type": ..., "code": ..., "provider_detail"?: ... } }
  // The message is already scrubbed server-side; prefer it so upstream provider
  // failures (e.g. "No allowed providers are available...") reach the user
  // instead of a generic fallback.
  const gatewayError = errorData?.error;
  if (gatewayError && typeof gatewayError === 'object') {
    if (
      typeof gatewayError.message === 'string' &&
      gatewayError.message.trim()
    ) {
      return gatewayError.message;
    }
    if (
      typeof gatewayError.provider_detail === 'string' &&
      gatewayError.provider_detail.trim()
    ) {
      return gatewayError.provider_detail;
    }
  }
  if (errorData && errorData.detail) {
    if (Array.isArray(errorData.detail)) {
      return errorData.detail
        .map((item: any) => item.msg || JSON.stringify(item))
        .join(', ');
    } else if (typeof errorData.detail === 'object') {
      // The house refusal shape is {code, message}: a sentence written for
      // the person who clicked, plus a machine-readable case. Print the
      // sentence. JSON.stringify used to put the whole envelope on screen,
      // braces and all.
      if (
        typeof errorData.detail.message === 'string' &&
        errorData.detail.message.trim()
      ) {
        const resume = errorData.detail.resume_command;
        return typeof resume === 'string' && resume
          ? `${errorData.detail.message} Resume locally: ${resume}`
          : errorData.detail.message;
      }
      return JSON.stringify(errorData.detail);
    }
    return String(errorData.detail);
  }
  return defaultMessage;
}

/** Pauses, in ms, before each new attempt to renew a session. */
const refreshRetryPauses = [250, 1500];

async function attemptRefresh(refreshTokenValue: string): Promise<Response> {
  return fetch(`${REST_API_PREFIX}/auth/refresh`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ refresh_token: refreshTokenValue }),
  });
}

function endSessionAndRedirect(): void {
  // The session is already dead (refresh rejected or missing), so there is
  // nothing to sign out on the server.
  void signOut({
    destination: '/login',
    rememberLocation: true,
    serverSignOut: false,
    navigate: (url) => Router.go(url),
  });
}

async function refreshToken(
  accessToken: string,
  refreshTokenValue: string | null
): Promise<RefreshResult> {
  // Only wait for a renewal of this pair, even before a storage event.
  if (refreshPromise?.current()) return refreshPromise.request;

  if (!refreshTokenValue) {
    endSessionAndRedirect();
    return { token: null, terminal: true };
  }

  // A reply belongs to the session that requested it, including a success
  // that arrives after sign-out or a switch to another account.
  const session = sessionEpoch;
  const current = (): boolean =>
    session === sessionEpoch &&
    localStorage.getItem('accessToken') === accessToken &&
    localStorage.getItem('refreshToken') === refreshTokenValue;
  const request = (async (): Promise<RefreshResult> => {
    try {
      let response: Response | null = null;
      // Retry a transient failure (network error or 5xx) after short pauses,
      // so a restart does not reach the page. Only a definitive 401/403 means
      // the refresh token itself is dead.
      for (let attempt = 0; ; attempt++) {
        try {
          response = await attemptRefresh(refreshTokenValue);
        } catch {
          // Network error (offline, deploy blip).
          response = null;
        }
        const pause = refreshRetryPauses[attempt];
        if ((response && response.status < 500) || pause === undefined) break;
        await new Promise((resolve) => setTimeout(resolve, pause));
        if (!current()) break;
      }

      // A 429 is the request rate limiter refusing this attempt, not the
      // server rejecting the refresh token: the session is still valid. It is
      // not retried here, because another attempt inside the same window
      // would only spend more of a budget shared with everyone behind this
      // address.
      if (!response || response.status >= 500 || response.status === 429) {
        // Still transient: keep the session. The next 401 will try again.
        console.error('Token refresh failed transiently; keeping session');
        return { token: null, terminal: false };
      }

      if (!current()) return { token: null, terminal: false };
      if (!response.ok) {
        // Definitive rejection (401/403/4xx): session is over.
        console.error(`Token refresh rejected with status ${response.status}`);
        rememberSessionEnd(response.headers.get('X-Session-End-Reason'));
        endSessionAndRedirect();
        return { token: null, terminal: true };
      }

      const data = await response.json();
      if (!current()) return { token: null, terminal: false };
      localStorage.setItem('accessToken', data.access_token);
      localStorage.setItem('refreshToken', data.refresh_token);

      if (typeof window !== 'undefined') {
        notifyTokenChange(accessToken, data.access_token);
      }

      return { token: data.access_token, terminal: false };
    } catch (error) {
      // Unexpected error (e.g. malformed JSON body). Treat as transient so a
      // broken deploy cannot log everyone out.
      console.error('Error refreshing token:', error);
      return { token: null, terminal: false };
    }
  })().finally(() => {
    if (refreshPromise?.request === request) refreshPromise = null;
  });
  refreshPromise = { current, request };
  return request;
}

export async function fetchWithTimeout(
  input: string,
  init: RequestInit = {},
  ms = 45000
): Promise<Response> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), ms);
  try {
    return await fetchWithAuth(input, { ...init, signal: controller.signal });
  } catch (error) {
    const aborted =
      (error instanceof DOMException && error.name === 'AbortError') ||
      (error instanceof Error && error.name === 'AbortError');
    if (aborted) {
      const timeoutError = new Error('Request timed out');
      timeoutError.name = 'TimeoutError';
      throw timeoutError;
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

/**
 * Options for the authenticated fetch helpers.
 *
 * `passive` marks a request nobody asked for: a boot-time load, a background
 * refresh, one leg of a `Promise.allSettled` that fills a page the reader is
 * already looking at. A paywall answer (402) to one of those is information
 * about the account, not a decision the reader just tried to make, so it must
 * not open the upgrade dialog. The rule is the founder decision of
 * 2026-09-16: the paywall modal appears only on a user action, never from a
 * background fetch. A passive call still returns the response, so the caller
 * can resolve it as "not entitled" and render nothing.
 *
 * The flag is not sent to the server and does not change the request.
 */
export interface AuthFetchOptions extends RequestInit {
  passive?: boolean;
  /** Only join reads started under the same profile. */
  profileScoped?: boolean;
  /** A reviewed write needs another explicit action after authentication. */
  noReplay?: boolean;
  /** A superseded operation must not be replayed after authentication. */
  isCurrent?: () => boolean;
  /** Revalidate a scoped operation before replaying a rejected request. */
  verifySession?: () => Promise<boolean>;
  /** 'step-up' permits only an explicit challenge followed by revalidation. */
  retryAuth?: boolean | 'step-up';
  /**
   * The answer serves the console frame, not one page. A read refused by a
   * busy server is otherwise not asked again once its page is left.
   */
  outlivesPage?: boolean;
  /**
   * A timed background check. When a busy server turns it away the next tick
   * asks again, so it adds no retries to the load.
   */
  poll?: boolean;
  /**
   * A read whose question travels in a POST body. It changes nothing, so the
   * reads already in the air stay valid.
   */
  readOnly?: boolean;
}

/**
 * Key under which an in-flight GET is shared with other callers.
 *
 * A passive read is namespaced with a printable `passive|` prefix so it never
 * shares a slot with the active read of the same URL. The separator must stay
 * a visible ASCII character: an invisible one (a NUL, a control byte) survives
 * type checking and tests but turns this file into "binary" for grep, ripgrep
 * and editor search. `|` cannot start a request URL, so `passive|<url>` can
 * never collide with a plain URL key, and `api.test.ts` asserts the key holds
 * printable characters only, so a later invisible edit fails the suite.
 */
export function coalesceKey(url: string, passive?: boolean): string {
  return passive === true ? `passive|${url}` : url;
}

/**
 * How long sign out waits for the server's next-page hint before falling
 * back to the default destination. Local state is cleared before the wait.
 */
export const SIGN_OUT_SERVER_TIMEOUT_MS = 5000;

/**
 * Whether `url` is a path on this origin (`/x`, never `//x` or a scheme).
 * Server-provided redirects are followed only when this holds.
 */
export function isSameOriginPath(url: unknown): url is string {
  if (typeof url !== 'string' || !url.startsWith('/')) return false;
  if (url.startsWith('//') || url.startsWith('/\\')) return false;
  return !/[\\\r\n\t]/.test(url);
}

export interface SignOutOptions {
  /** Where to go when the server names no next step. Defaults to `/`. */
  destination?: string;
  /** Remember the current location so login can return to it. */
  rememberLocation?: boolean;
  /**
   * Ask the server to end the session first. Skipped when the session is
   * already known to be dead (refresh rejected).
   */
  serverSignOut?: boolean;
  /** Navigation for the default destination (tests, SPA routing). */
  navigate?: (url: string) => void;
  /**
   * Full page load for a server-named next page, which may belong to
   * another app on this origin. Defaults to `window.location.assign`.
   */
  assign?: (url: string) => void;
}

async function requestServerSignOut(token: string): Promise<string | null> {
  const controller =
    typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = controller
    ? setTimeout(() => controller.abort(), SIGN_OUT_SERVER_TIMEOUT_MS)
    : null;
  try {
    const response = await Promise.resolve(
      fetch(REST_API_PREFIX + '/auth/logout', {
        method: 'POST',
        headers: { Authorization: `Bearer ${token}` },
        signal: controller?.signal,
      })
    );
    if (!response || !response.ok) return null;
    const body = (await response.json()) as { redirect_url?: unknown };
    return isSameOriginPath(body?.redirect_url) ? body.redirect_url : null;
  } catch {
    // Offline or timed out: local sign out still proceeds.
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

/**
 * The one sign out path of the console.
 *
 * Asks the server to end the current session (it may name a same-origin
 * page to go to next), clears the local JWT credentials, tells listeners
 * through `auth-change`, and navigates. Used by the header Sign out
 * controls, Security "Sign out everywhere" and expired-session handling so
 * those paths cannot drift.
 *
 * @returns The URL navigated to.
 */
export async function signOut(options: SignOutOptions = {}): Promise<string> {
  const {
    destination = '/',
    rememberLocation = false,
    serverSignOut = true,
    navigate = (url: string) => {
      window.location.assign(url);
    },
    assign = (url: string) => {
      window.location.assign(url);
    },
  } = options;

  // The request carries the captured token, so local state is cleared at
  // once and the server answer is awaited only for its next-page hint.
  const token = localStorage.getItem('accessToken');
  const serverAnswer: Promise<string | null> =
    serverSignOut && token
      ? requestServerSignOut(token)
      : Promise.resolve(null);

  // The pages clear their forms below, so read the open one first.
  const form = rememberLocation ? openFormAddress() : undefined;
  localStorage.removeItem('accessToken');
  localStorage.removeItem('refreshToken');
  // The synchronous auth-change listener invalidates the caches once.
  window.dispatchEvent(
    new CustomEvent('auth-change', { bubbles: true, composed: true })
  );
  // Somebody chose to sign out: leave nothing for the next person.
  if (!rememberLocation) dropAllDrafts();

  if (
    rememberLocation &&
    !window.location.pathname.startsWith('/login') &&
    !window.location.pathname.startsWith('/register')
  ) {
    localStorage.setItem(
      'loginRedirect',
      form?.address ||
        window.location.pathname + window.location.search + window.location.hash
    );
    rememberLostSession(form?.kept ?? false);
  }

  void Promise.resolve(fetch('/logout', { method: 'GET' })).catch(() => {
    // Best effort: local credentials are already gone.
  });

  const serverRedirect = await serverAnswer;
  if (serverRedirect) {
    assign(serverRedirect);
    return serverRedirect;
  }
  navigate(destination);
  return destination;
}

export async function fetchWithAuth(
  url: string,
  options: AuthFetchOptions = {}
): Promise<Response> {
  const method = (options.method || 'GET').toUpperCase();
  if (method !== 'GET' && method !== 'HEAD' && !options.readOnly) {
    // A write makes every read already in the air a read of the past: a
    // caller that asks again after this must get a request of its own, not
    // join one that started before the change.
    clearBootAccount();
    inFlightGets.clear();
    invalidateOverviewLoads();
    // A reprice, backfill or import can change any window, closed or not.
    clearCostReadCache();
  }
  // Only plain reads: a body, a signal or a custom header makes the call the
  // caller's own, and anything that is not a GET may change something.
  // A read that must bypass the HTTP cache is its own request too: callers
  // that ask that way count on an answer nobody else started.
  const coalescable =
    method === 'GET' &&
    !options.body &&
    !options.signal &&
    !options.isCurrent &&
    !options.verifySession &&
    !options.noReplay &&
    options.retryAuth !== false &&
    !options.headers &&
    options.cache !== 'reload' &&
    options.cache !== 'no-store';
  const page: ReadPage = {
    path: options.outlivesPage ? null : window.location.pathname,
  };
  if (coalescable) {
    // Passive and active reads of the same URL are coalesced separately. They
    // ask the same question but they answer to different people: joining a
    // background load would either swallow the modal a click deserves or pop
    // one nobody asked for, depending on which request happened to start
    // first.
    // A click must not inherit the refusal a background check accepts.
    const key =
      (options.poll ? 'poll|' : '') + coalesceKey(url, options.passive);
    const pending = inFlightGets.get(key);
    // A cross-tab storage event can arrive after this request starts.
    const token = localStorage.getItem('accessToken');
    // A profile can renew without token rotation. Distinguish invalidations
    // even while the next profile is still being fetched.
    const profileScope = options.profileScoped
      ? (currentUserProfile() ?? userProfileEpoch)
      : undefined;
    if (pending?.token === token && pending.profileScope === profileScope) {
      // The read now also serves the page that joins it.
      if (pending.page.path !== null) pending.page.path = page.path;
      return (await pending.request).clone();
    }
    const request = performFetchWithAuth(url, options, page, token).finally(
      () => {
        if (inFlightGets.get(key)?.request === request) {
          inFlightGets.delete(key);
        }
      }
    );
    inFlightGets.set(key, { token, profileScope, page, request });
    // The first caller gets a clone too, so every caller reads its own body.
    return (await request).clone();
  }
  return performFetchWithAuth(url, options, page);
}

/** What a toast says when the server's 429 carries no sentence of its own. */
export const RATE_LIMIT_FALLBACK_MESSAGE =
  'Too many requests. Try again in a moment.';

/**
 * The sentence for a rate-limited request: the server's `detail` when it sent
 * one, otherwise a generic line that names `Retry-After` when present. Reads
 * a clone so the caller can still consume the body.
 */
async function rateLimitMessage(response: Response): Promise<string> {
  let body: any = null;
  try {
    body = await response.clone().json();
  } catch {
    // Non-JSON 429 (a proxy page, an empty body): fall back below.
  }
  // Only a sentence is worth a toast: a bare `{code}` envelope is not.
  const detail = body?.detail;
  const fromServer =
    typeof detail === 'string'
      ? detail
      : typeof detail?.message === 'string'
        ? detail.message
        : typeof body?.error?.message === 'string'
          ? body.error.message
          : '';
  if (fromServer.trim()) return fromServer;
  const retryAfter = Number(response.headers.get('Retry-After'));
  if (Number.isFinite(retryAfter) && retryAfter > 0) {
    const seconds = Math.ceil(retryAfter);
    return `Too many requests. Try again in ${seconds} second${
      seconds === 1 ? '' : 's'
    }.`;
  }
  return RATE_LIMIT_FALLBACK_MESSAGE;
}

function performFetchWithAuth(
  url: string,
  requested: AuthFetchOptions,
  page: ReadPage,
  accessToken = localStorage.getItem('accessToken')
): Promise<Response> {
  const answered = requestStarted();
  const sent = sendWithAuth(url, requested, page, accessToken);
  // Counted beside the answer, so nobody gets it a tick later.
  sent.then(answered, answered);
  return sent;
}

async function sendWithAuth(
  url: string,
  requested: AuthFetchOptions,
  page: ReadPage,
  accessToken: string | null
): Promise<Response> {
  // Keep the console's effect and lifetime guards out of the fetch options.
  const {
    passive: isPassive,
    profileScoped: _profileScoped,
    noReplay,
    isCurrent,
    verifySession,
    retryAuth = true,
    outlivesPage,
    poll,
    readOnly: _readOnly,
    ...options
  } = requested;
  const passive = isPassive === true;
  const session = sessionEpoch;
  // A response can arrive before abort while its body is still being parsed.
  const current = (): boolean =>
    session === sessionEpoch &&
    !options.signal?.aborted &&
    (!isCurrent || isCurrent());
  const originalRefresh = localStorage.getItem('refreshToken');

  if (!accessToken) {
    // This case should ideally not be hit if the app is correctly protecting routes
    console.error('No access token found');
    if (
      typeof window !== 'undefined' &&
      !window.location.pathname.startsWith('/login') &&
      !window.location.pathname.startsWith('/register') &&
      // The session end already named the form to return to.
      !sessionEndPending()
    ) {
      localStorage.setItem(
        'loginRedirect',
        window.location.pathname + window.location.search + window.location.hash
      );
    }
    Router.go('/login');
    throw new Error('Not authenticated');
  }

  const headers = new Headers(options.headers || {});
  headers.set('Authorization', `Bearer ${accessToken}`);
  options.headers = headers;

  const overviewRead =
    (options.method || 'GET').toUpperCase() === 'GET' &&
    !options.signal &&
    !options.body &&
    !requested.headers &&
    !noReplay &&
    !verifySession &&
    retryAuth &&
    options.cache !== 'reload' &&
    options.cache !== 'no-store'
      ? readOverviewInput(url, accessToken)
      : null;
  // A canceled Overview load ends that page's reads. The frame still needs
  // its answer, so it asks the network instead.
  const overviewResponse = overviewRead
    ? await (outlivesPage ? overviewRead.catch(() => null) : overviewRead)
    : null;
  let response = overviewResponse ?? (await fetch(url, options));
  if (
    !poll &&
    isRefusedRead(response) &&
    ['GET', 'HEAD'].includes((options.method || 'GET').toUpperCase())
  ) {
    // A read with a signal lives as long as its owner says. Others end with
    // the page that asked for them.
    response = await retryRefusedRead(response, () => fetch(url, options), {
      key: url,
      passive,
      signal: options.signal,
      wanted: () =>
        current() &&
        !!localStorage.getItem('accessToken') &&
        (!!options.signal ||
          page.path === null ||
          page.path === window.location.pathname),
    });
  }

  if (!current()) return response;
  if (response.status === 401 && retryAuth) {
    // Check if the 401 is actually a gateway upstream error (e.g., invalid Anthropic or OpenAI API key).
    // Gateway errors return a JSON envelope with an 'error' object rather than FastAPI's 'detail'.
    const errorData = await response
      .clone()
      .json()
      .catch(() => null);
    if (!current()) return response;

    // Storage can change before the corresponding event. Recheck the
    // original membership and the exact token before any replay.
    const retryWith = async (token: string | null): Promise<Response> => {
      if (
        noReplay ||
        !token ||
        !current() ||
        !sameTokenMembership(accessToken, token) ||
        localStorage.getItem('accessToken') !== token
      )
        return response;
      const refresh = localStorage.getItem('refreshToken');
      if (verifySession && !(await verifySession())) return response;
      if (
        !current() ||
        localStorage.getItem('accessToken') !== token ||
        localStorage.getItem('refreshToken') !== refresh
      )
        return response;
      headers.set('Authorization', `Bearer ${token}`);
      // A second refusal goes to the caller without another retry.
      return fetch(url, options);
    };
    if (errorData?.detail?.code === 'step_up_required') {
      const unchanged = (): boolean =>
        localStorage.getItem('accessToken') === accessToken &&
        localStorage.getItem('refreshToken') === originalRefresh;
      if (passive || !unchanged()) return response;
      const { requestStepUp } = await import('./components/step-up-dialog');
      if (!current() || !unchanged()) return response;
      if (!(await requestStepUp(errorData.detail.methods || ['enroll'])))
        return response;
      // A reviewed write needs another explicit action after step-up.
      if (noReplay || (retryAuth === 'step-up' && !verifySession))
        return response;
      return retryWith(localStorage.getItem('accessToken'));
    }
    if (
      noReplay ||
      retryAuth === 'step-up' ||
      ['invalid_code', 'challenge_expired', 'challenge_locked'].includes(
        errorData?.detail?.code
      ) ||
      (errorData && typeof errorData === 'object' && 'error' in errorData)
    )
      return response;

    const currentToken = localStorage.getItem('accessToken');
    if (!currentToken || (isCurrent && currentToken !== accessToken))
      return response;
    if (currentToken !== accessToken) return retryWith(currentToken);

    if (localStorage.getItem('refreshToken') !== originalRefresh)
      return response;
    const refreshResult = await refreshToken(accessToken, originalRefresh);
    if (refreshResult.token && current()) {
      response = await retryWith(refreshResult.token);
    } else if (refreshResult.terminal) {
      // Refresh token definitively rejected; refreshToken() already cleared
      // storage and redirected to /login.
      throw new Error('Failed to refresh token, redirecting to login.');
    }
    // Transient refresh failure: fall through and return the original 401
    // response without destroying the session. The next request retries.
  }

  if (!current()) return response;
  if (response.status === 403) {
    const body = await response
      .clone()
      .json()
      .catch(() => null);
    if (
      current() &&
      body?.detail?.code === 'strong_sign_in_required' &&
      body.detail.enroll_only === true
    ) {
      Router.go('/enroll-sign-in');
    }
  }

  // A passive request is not a user action, so neither of the two answers
  // below is allowed to interrupt the page. The caller reads the status and
  // decides what to leave out.
  if (response.status === 429 && !passive) {
    // A rate limit is not a paywall. Core sends 429 for ordinary limits (test
    // pushes per minute, operator notes per hour, a full delivery queue), and
    // on a deployment that sells nothing the upgrade dialog led to a page
    // saying there are no plans. Say what the server said, as a toast.
    const message = await rateLimitMessage(response);
    if (!current()) return response;
    window.dispatchEvent(
      new CustomEvent('show-toast', {
        detail: {
          message,
          variant: 'warning',
        },
      })
    );
  }

  if (response.status === 402 && !passive) {
    // Premium gate (T2): the endpoint answered with the upgrade contract.
    // Read the feature from a clone so callers can still consume the body.
    let feature = '';
    try {
      const body = await response.clone().json();
      if (body?.detail?.code === 'upgrade_required') {
        feature = String(body.detail.feature || '');
      }
    } catch {
      // Non-JSON 402: still show the generic upgrade modal.
    }
    if (!current()) return response;
    window.dispatchEvent(
      new CustomEvent('show-upgrade-modal', {
        detail: { feature, code: 'upgrade_required' },
        bubbles: true,
        composed: true,
      })
    );
  }

  return response;
}

/**
 * What the checkout endpoint answered.
 *
 * The server always names its own outcome: `action` says what the client
 * should do, `code` identifies the case for tests and logs, and `message` is
 * a plain sentence written for the person who clicked. The client never
 * invents a sentence when the server sent one. An older server may omit
 * `message` on `refresh`; the helper fills a speakable fallback so the
 * modal cannot go silent.
 */
export interface CheckoutOutcome {
  /** `redirect`, `refresh`, or whatever a future server adds. */
  action: string;
  /** Stable machine-readable case, e.g. `subscription_exists`. */
  code?: string;
  /** Sentence to show the user. Server words when present. */
  message: string;
  /** Present for `redirect`; the page is already navigating. */
  url?: string;
}

/**
 * Event asking any mounted billing view to re-read the subscription summary.
 *
 * Reused verbatim from the plan comparison so there is one refresh signal in
 * the app rather than two. Dispatched on `window` here because this module has
 * no element to bubble from.
 */
export const BILLING_SUBSCRIPTION_CHANGED = 'billing-subscription-changed';

let _checkoutInFlight = false;

/**
 * Start a Stripe checkout from inside the console (upgrade-modal flow).
 *
 * ``returnTo`` must be a same-origin path; checkout-success reconciles the
 * subscription by session_id (webhook-independent) and redirects back there.
 * Single shared helper: the modal, pricing page, and any future upgrade
 * button all call this, so plan/interval/return handling never drifts.
 *
 * Resolves for every outcome the server considers normal, including the ones
 * that do not navigate: a caller that only awaits this call still gets a
 * sentence to display. Only a refusal (non-2xx) or a body the client cannot
 * act on throws, and then the thrown message is the server's own whenever it
 * sent one.
 *
 * @returns The server's outcome, or `null` when a checkout is already running.
 */
export async function startCheckout(
  planId: string,
  interval: 'month' | 'year',
  returnTo?: string,
  isCurrent?: () => boolean,
  verifySession?: () => Promise<boolean>
): Promise<CheckoutOutcome | null> {
  return runCheckout(
    planId,
    interval,
    returnTo,
    false,
    isCurrent,
    verifySession
  );
}

/**
 * Start a Stripe checkout for a visitor who has no account yet.
 *
 * Stripe collects the email, the card and the username, and
 * `checkout-success` creates the account from the completed session, so
 * signing up and subscribing are one step instead of two. The one difference
 * from {@link startCheckout} is the transport: this call must not go through
 * `fetchWithAuth`, which treats a missing token as a dead session and sends
 * the browser to the login page, which is exactly the detour this flow
 * exists to remove. Backing out at Stripe returns to the pricing page.
 */
export async function startAnonymousCheckout(
  planId: string,
  interval: 'month' | 'year'
): Promise<CheckoutOutcome | null> {
  return runCheckout(planId, interval, undefined, true);
}

async function runCheckout(
  planId: string,
  interval: 'month' | 'year',
  returnTo: string | undefined,
  anonymous: boolean,
  isCurrent?: () => boolean,
  verifySession?: () => Promise<boolean>
): Promise<CheckoutOutcome | null> {
  if (_checkoutInFlight) return null; // double-click guard: one Stripe tab
  _checkoutInFlight = true;
  try {
    const request: RequestInit = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        plan_id: planId,
        interval,
        return_to: returnTo ?? null,
      }),
    };
    const response = anonymous
      ? await fetchPublic(
          REST_API_PREFIX + '/billing/create-checkout-session',
          request
        )
      : await fetchWithAuth(
          REST_API_PREFIX + '/billing/create-checkout-session',
          { ...request, isCurrent, verifySession }
        );
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      const detail = body.detail;
      // catalog_not_synced carries its own message ("not available for
      // purchase yet"): the offer has not changed, the deployment is
      // incomplete, so refreshing the comparison would not help.
      const message = ['legacy_plan_unavailable'].includes(detail?.code)
        ? 'This offer has changed. Refresh the plan comparison before choosing a plan.'
        : typeof detail?.message === 'string'
          ? detail.message
          : typeof detail === 'string'
            ? detail
            : 'Checkout is unavailable. Review the current plans or try again.';
      throw new Error(message);
    }
    const result = await response.json().catch(() => ({}));
    const message =
      typeof result?.message === 'string' && result.message.trim()
        ? result.message
        : '';
    if (verifySession && !(await verifySession())) return null;
    if (isCurrent && !isCurrent()) return null;
    const outcome: CheckoutOutcome = {
      action: typeof result?.action === 'string' ? result.action : '',
      code: typeof result?.code === 'string' ? result.code : undefined,
      message,
      url: typeof result?.url === 'string' ? result.url : undefined,
    };
    if (outcome.action === 'redirect' && outcome.url) {
      window.location.href = outcome.url;
      return outcome;
    }
    if (outcome.action === 'refresh') {
      // Nothing to buy: the account already has what it was about to check
      // out, so the stale view is the whole problem. Ask the billing views to
      // re-read the summary and hand the sentence back instead of throwing,
      // because this is a success for the user even though no tab opened.
      // An older server omits `message`; do not let the dialog go silent.
      if (!outcome.message) {
        outcome.message =
          'Your subscription is already up to date. Nothing was charged.';
      }
      window.dispatchEvent(new CustomEvent(BILLING_SUBSCRIPTION_CHANGED));
      return outcome;
    }
    // An action this build cannot perform. The server still explained itself,
    // and its sentence beats "Unexpected checkout response", which told the
    // person who clicked nothing at all.
    throw new Error(
      message ||
        'Checkout could not be started. Review the current plans or try again.'
    );
  } finally {
    _checkoutInFlight = false;
  }
}

export interface Entitlements {
  premium: boolean;
  reason: string;
}

/** Authed boot-time entitlement state (passive UI only; 402s are the gate). */
export async function getEntitlements(): Promise<Entitlements> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/entitlements'
  );
  if (!response.ok) {
    // Fail-open for UI purposes: never degrade the console over a hint.
    return { premium: true, reason: 'unavailable' };
  }
  return response.json();
}

/**
 * The first-login plan choice, as the billing plugin decides it.
 *
 * `show` is the server's decision, not a hint the client re-derives: it
 * depends on the account's subscription history and on whether this person
 * may buy for the account, neither of which the console can see. `reason`
 * names the case for support and for tests.
 */
export interface PlanChoiceState {
  show: boolean;
  reason: string;
  /** Configured trial length, so the screen states the terms it offers. */
  trial_days: number;
}

const NO_PLAN_CHOICE: PlanChoiceState = {
  show: false,
  reason: 'unavailable',
  trial_days: 0,
};

/**
 * A durable "no" from the plugin, remembered for this tab.
 *
 * The core profile flag only flips when something is written down, and the
 * plugin has refusals that write nothing: a member who cannot buy for the
 * account, or an account whose subscription was created by a path that did
 * not stamp the user. Those people would otherwise re-ask on every console
 * load for the life of the account, forever, to be told the same thing.
 *
 * `unavailable` is deliberately not durable. That is the answer for a 404,
 * a 500 or a dropped connection, and re-asking after the plugin comes back
 * is the behaviour that heals itself.
 */
let planChoiceSettled: PlanChoiceState | null = null;

/**
 * Ask whether this person still owes the product a plan decision.
 *
 * Only ever called when the `billing` feature is on AND the core profile
 * already said the choice is open, so an OSS console and a settled account
 * both issue zero requests here. The endpoint lives on the billing plugin,
 * so an instance without billing answers 404 and this resolves to "do not
 * ask". Never throws: a failed question must not become an error screen in
 * front of the console.
 *
 * Passive, like every other question the console asks on its own behalf: a
 * rate limit on a request nobody made must not raise a dialog.
 *
 * A durable refusal is remembered for the tab, so the cohorts the plugin
 * turns away without writing anything down ask once rather than on every
 * page load.
 */
export async function getPlanChoice(): Promise<PlanChoiceState> {
  if (planChoiceSettled) return planChoiceSettled;
  try {
    const response = await fetchWithAuth(
      REST_API_PREFIX + '/billing/plan-choice',
      {
        passive: true,
      }
    );
    if (!response.ok) return NO_PLAN_CHOICE;
    const body = await response.json();
    const state: PlanChoiceState = {
      show: body?.show === true,
      reason: typeof body?.reason === 'string' ? body.reason : 'unavailable',
      trial_days: Number(body?.trial_days) || 0,
    };
    if (!state.show && state.reason !== 'unavailable') {
      planChoiceSettled = state;
    }
    return state;
  } catch {
    return NO_PLAN_CHOICE;
  }
}

/**
 * Record that this person chose the free plan.
 *
 * Only the free arm calls this. A paid choice is recorded server-side when
 * the checkout completes, so that backing out at Stripe returns to the
 * choice screen instead of leaving somebody on Free who meant to pay.
 *
 * Throws on a failed write, unlike most of this file: the caller is about to
 * take the screen down, and taking it down over a write that did not happen
 * would send the person into the console and then ask again on the next
 * load, which reads as a bug rather than as onboarding.
 */
export async function recordFreePlanChoice(): Promise<void> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/plan-choice',
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    throw new Error('Could not record your choice. Try again.');
  }
}

/**
 * One plan limit the account is close to, as the billing plugin sees it.
 *
 * `ratio` is used/limit clamped to [0, 1]; `limit` is always a real number
 * because unlimited items are dropped server-side. `unlocks_at_plan` is the
 * cheapest plan that raises the limit, or null when nothing does.
 */
export interface UsageNudge {
  key: string;
  ratio: number;
  used: number;
  limit: number;
  unit: string;
  plan_id: string;
  unlocks_at_plan: string | null;
}

/**
 * The plan's analytics window, stated apart from the nudge list.
 *
 * The console ends a chronological list with a row saying where the plan
 * stops showing history. That row is a fact about the plan, not about
 * consumption, so it is not inferred from `nudges`: an account with a 90 day
 * window and a week of data is nowhere near any threshold and still needs
 * the row. Null means no finite window, and then there is no row.
 */
export interface AnalyticsWindow {
  days: number;
  /** Cheapest purchasable plan with a longer window, or null at the top. */
  unlocks_at_plan: string | null;
  /** That plan's catalog name, so the console never title-cases an id. */
  unlocks_at_plan_name: string | null;
}

/** Everything the console needs to nudge this account, in one answer. */
export interface UsageNudges {
  nudges: UsageNudge[];
  analytics_window: AnalyticsWindow | null;
  /** Ratio at which the server says nudging starts, or null if unstated. */
  threshold: number | null;
  /** The ladder a dismissed nudge climbs back over, or null if unstated. */
  bands: number[] | null;
}

/** No plugin, no answer, nothing to draw. The OSS console's whole story. */
export const NO_USAGE_NUDGES: UsageNudges = {
  nudges: [],
  analytics_window: null,
  threshold: null,
  bands: null,
};

/**
 * Usage against plan limits, for the nudge banner and the cutoff row.
 *
 * Advisory only, fetched in the background, so every failure is "no
 * nudges": OSS has no billing plugin and answers 404, a server older than
 * this endpoint answers 404 or 405, and a network error must never take a
 * console page down over chrome. A body that is not the documented envelope
 * is the same answer, because half-understood chrome is worse than none.
 *
 * Passive for the same reason: nobody asked for it. A rate limit or a gate
 * on a banner nobody requested must not interrupt the page with a dialog.
 */
export async function getUsageNudges(): Promise<UsageNudges> {
  // The server caches this answer for 60 s per account and the banner asks on
  // every console mount, so a fresh answer here is the server's cached one
  // anyway. Reuse it instead of paying a round trip on each navigation
  // (#1590).
  const epoch = usageNudgesEpoch;
  if (
    usageNudgesCache &&
    Date.now() - usageNudgesCache.at < USAGE_NUDGES_TTL_MS
  ) {
    return usageNudgesCache.value;
  }
  const value = await fetchUsageNudges();
  if (epoch === usageNudgesEpoch) {
    usageNudgesCache = { value, at: Date.now() };
  }
  return value;
}

/** How long one nudges answer is reused; matches the server cache. */
const USAGE_NUDGES_TTL_MS = 60_000;
let usageNudgesCache: { value: UsageNudges; at: number } | null = null;
let usageNudgesEpoch = 0;

/** Forget the reused nudges answer, so the next caller asks the server. */
export function invalidateUsageNudges(): void {
  usageNudgesCache = null;
  usageNudgesEpoch += 1;
}

async function fetchUsageNudges(): Promise<UsageNudges> {
  // Only the billing plugin has the route. Asking an install without it
  // answered 404 on every console page. A server that does not say is asked.
  const features = await getFeatures().catch(() => null);
  if (features?.features && features.features.billing !== true) {
    return NO_USAGE_NUDGES;
  }
  try {
    const response = await fetchWithAuth(REST_API_PREFIX + '/billing/nudges', {
      passive: true,
    });
    if (!response.ok) {
      return NO_USAGE_NUDGES;
    }
    const data: unknown = await response.json();
    // A bare list is the shape this endpoint carried before the window and
    // the ladder joined it. Reading it costs one line and makes the order
    // the two repositories deploy in stop mattering.
    if (Array.isArray(data)) {
      return { ...NO_USAGE_NUDGES, nudges: data as UsageNudge[] };
    }
    if (!data || typeof data !== 'object') {
      return NO_USAGE_NUDGES;
    }
    const body = data as Partial<UsageNudges>;
    return {
      nudges: Array.isArray(body.nudges) ? body.nudges : [],
      analytics_window:
        body.analytics_window && typeof body.analytics_window === 'object'
          ? body.analytics_window
          : null,
      threshold: typeof body.threshold === 'number' ? body.threshold : null,
      bands: Array.isArray(body.bands) ? body.bands : null,
    };
  } catch {
    return NO_USAGE_NUDGES;
  }
}

export type {
  AIModel,
  DuplicatePair,
  Issue,
  ManagedAgentSummary,
} from './types';
export type IssueDuplicateResolutionRequest = Record<string, unknown>;
export type { UserPermissions } from './permissions';
export {
  PermissionError,
  hasPermission,
  hasAnyPermission,
  isRbacActive,
  permissionErrorFromResponse,
} from './permissions';
export async function fetchPublic(
  url: string,
  options: RequestInit = {}
): Promise<Response> {
  const response = await fetch(url, options);
  // You might want to add basic error handling here if needed
  return response;
}

export class AuthedElement extends LitElement {
  protected async fetchData(url: string, options: RequestInit = {}) {
    try {
      const response = await fetchWithAuth(url, options);
      if (response.status === 403) {
        throw await permissionErrorFromResponse(response);
      }
      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }
      return await response.json();
    } catch (error) {
      console.error('Failed to fetch data:', error);
      // Re-throw permission errors so views can render a dedicated empty state
      // instead of silently collapsing into a blank page.
      if (error instanceof PermissionError) {
        throw error;
      }
      // The fetchWithAuth function handles redirection on auth failure
      return null;
    }
  }
}

export async function getApiUsageStats() {
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/api-usage');
  if (!response.ok) {
    throw new Error('Failed to fetch API usage stats');
  }
  return response.json();
}

export interface GatewayUsageSummaryParams {
  startDate?: string;
  endDate?: string;
  runtimePrincipalId?: string;
  includeBreakdown?: boolean;
  /**
   * One model's "failures since" moment, ISO 8601, for the per-model summary.
   * Asks the API how many of the window's failures arrived after the moment a
   * failure was acknowledged, so the page can say "2 failed since fix".
   */
  failedSince?: string;
  /**
   * The same question for the batch overview, one `<ai_model_id>:<ISO>` pair
   * per model. Only models with an acknowledged failure need to be listed.
   */
  failedSinceByModel?: string[];
}

export interface GatewayUsageSearchParams extends GatewayUsageSummaryParams {
  query?: string;
  providerName?: string;
  modelAlias?: string;
  flowId?: string;
  runtimeSessionId?: string;
  sessionSourceType?: string;
  limit?: number;
  offset?: number;
  /**
   * Count every match (`total`). Off by default for the console: no view
   * reads it, and the count is the slow part on a busy account (#1582).
   */
  includeTotal?: boolean;
}

export interface RuntimeSessionListParams extends GatewayUsageSummaryParams {
  flowExecutionId?: string;
  includeRelated?: boolean;
  sessionIds?: string[];
  workspaceId?: string;
  sort?: 'last_activity' | 'started' | 'cost' | 'requests';
  query?: string;
  nameOnly?: boolean;
  sessionSourceType?: string;
  /**
   * Agent kind: sessions of managed agents of that kind or recorded from
   * that source, so a live Cursor enrollment (source `desktop_agent`) counts.
   */
  agentKind?: string;
  status?: 'all' | 'active' | 'ended';
  /** Only sessions holding an available artifact: `any` or one kind. */
  hasArtifacts?: string;
  /** Only sessions of managed agents this user owns; none when they own none. */
  ownerUserId?: string;
  /** Managed agent id: only that agent's sessions. */
  agent?: string;
  limit?: number;
  offset?: number;
}

export interface RuntimeSessionDetailParams {}

export interface RuntimeSessionInteractionsParams {
  interactionQuery?: string;
  interactionLimit?: number;
  interactionOffset?: number;
}

export interface ManagedAgentListParams {
  query?: string;
  nameOnly?: boolean;
  tags?: string;
  /** Exact username, email or shown name of the owner. */
  owner?: string;
  agentKind?: string;
  lastSeenAfter?: string;
  status?: 'all' | 'active' | 'ended';
  limit?: number;
  offset?: number;
}

function buildGatewayUsageQuery(params: GatewayUsageSearchParams = {}): string {
  const queryParams = new URLSearchParams();

  if (params.startDate) {
    queryParams.set('start_date', params.startDate);
  }

  if (params.endDate) {
    queryParams.set('end_date', params.endDate);
  }

  if (params.query) {
    queryParams.set('query', params.query);
  }

  if (params.providerName) {
    queryParams.set('provider_name', params.providerName);
  }

  if (params.modelAlias) {
    queryParams.set('model_alias', params.modelAlias);
  }

  if (params.flowId) {
    queryParams.set('flow_id', params.flowId);
  }

  if (params.runtimeSessionId) {
    queryParams.set('runtime_session_id', params.runtimeSessionId);
  }

  if (params.runtimePrincipalId) {
    queryParams.set('runtime_principal_id', params.runtimePrincipalId);
  }

  if (params.sessionSourceType) {
    queryParams.set('session_source_type', params.sessionSourceType);
  }

  if (params.includeBreakdown !== undefined) {
    queryParams.set('include_breakdown', String(params.includeBreakdown));
  }

  if (params.failedSince) {
    queryParams.set('failed_since', params.failedSince);
  }

  for (const pair of params.failedSinceByModel || []) {
    queryParams.append('failed_since', pair);
  }

  if (typeof params.limit === 'number') {
    queryParams.set('limit', String(params.limit));
  }

  if (typeof params.offset === 'number') {
    queryParams.set('offset', String(params.offset));
  }

  const queryString = queryParams.toString();
  return queryString ? `?${queryString}` : '';
}

function buildRuntimeSessionListQuery(
  params: RuntimeSessionListParams = {},
  includePromptPreviews = true
): string {
  const queryParams = new URLSearchParams();
  if (params.nameOnly) queryParams.set('name_only', 'true');

  if (!includePromptPreviews)
    queryParams.set('include_prompt_previews', 'false');
  if (params.sort) queryParams.set('sort', params.sort);
  if (params.startDate) {
    queryParams.set('start_date', params.startDate);
  }
  if (params.endDate) {
    queryParams.set('end_date', params.endDate);
  }
  if (params.query) {
    queryParams.set('query', params.query);
  }
  if (params.sessionSourceType) {
    queryParams.set('session_source_type', params.sessionSourceType);
  }
  if (params.agentKind) {
    queryParams.set('agent_kind', params.agentKind);
  }
  if (params.status) {
    queryParams.set('status', params.status);
  }
  if (params.workspaceId) queryParams.set('workspace_id', params.workspaceId);
  if (params.hasArtifacts) {
    queryParams.set('has_artifacts', params.hasArtifacts);
  }
  if (params.ownerUserId) {
    queryParams.set('owner_user_id', params.ownerUserId);
  }
  if (params.agent) {
    queryParams.set('agent', params.agent);
  }
  if (typeof params.limit === 'number') {
    queryParams.set('limit', String(params.limit));
  }
  if (typeof params.offset === 'number') {
    queryParams.set('offset', String(params.offset));
  }

  if (params.flowExecutionId) {
    queryParams.set('flow_execution_id', params.flowExecutionId);
  }
  if (params.includeRelated) queryParams.set('include_related', 'true');
  const queryString = queryParams.toString();
  return queryString ? `?${queryString}` : '';
}

function buildManagedAgentListQuery(
  params: ManagedAgentListParams = {}
): string {
  const queryParams = new URLSearchParams();
  if (params.nameOnly) queryParams.set('name_only', 'true');

  if (params.query) {
    queryParams.set('query', params.query);
  }
  if (params.tags) {
    queryParams.set('tags', params.tags);
  }
  if (params.owner) {
    queryParams.set('owner', params.owner);
  }
  if (params.agentKind) {
    queryParams.set('agent_kind', params.agentKind);
  }
  if (params.lastSeenAfter) {
    queryParams.set('last_seen_after', params.lastSeenAfter);
  }
  if (params.status) {
    queryParams.set('status', params.status);
  }
  if (typeof params.limit === 'number') {
    queryParams.set('limit', String(params.limit));
  }
  if (typeof params.offset === 'number') {
    queryParams.set('offset', String(params.offset));
  }

  const queryString = queryParams.toString();
  return queryString ? `?${queryString}` : '';
}

/**
 * One page of the session breakdown: every model row of `limit` sessions
 * from `offset`, most recent first. The first page carries `total_sessions`.
 */
export interface SessionPage {
  limit: number;
  offset: number;
}

function appendSessionPage(query: URLSearchParams, page?: SessionPage) {
  if (!page) return;
  query.set('session_limit', String(page.limit));
  query.set('session_offset', String(page.offset));
}

export async function getAccountGatewayUsageSummary(
  params: GatewayUsageSummaryParams & {
    breakdowns?: (
      | 'models'
      | 'flows'
      | 'sessions'
      | 'tools'
      | 'tool_invocations'
      | 'days'
      | 'agents'
    )[];
    sessionPage?: SessionPage;
    attributedFlowsOnly?: boolean;
    deferAgentEstimates?: boolean;
  } = {}
): Promise<AccountGatewayUsageSummaryResponse> {
  const query = new URLSearchParams(
    buildGatewayUsageQuery(params).replace(/^\?/, '')
  );
  for (const section of params.breakdowns || [])
    query.append('breakdown', section);
  if (params.attributedFlowsOnly) query.set('attributed_flows_only', 'true');
  if (params.deferAgentEstimates) query.set('defer_agent_estimates', 'true');
  appendSessionPage(query, params.sessionPage);
  const queryString = query.size ? `?${query.toString()}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/gateway-usage/summary${queryString}`
  );
  if (
    response.status === 422 &&
    params.breakdowns?.includes('tool_invocations')
  ) {
    // The console and API can be deployed separately. Older servers reject
    // this selector as an unknown literal before running any aggregates.
    const body: {
      detail?: { type?: string; input?: unknown; loc?: unknown[] }[];
    } | null = await response
      .clone()
      .json()
      .catch(() => null);
    if (
      Array.isArray(body?.detail) &&
      body.detail.length > 0 &&
      body.detail.every(
        (error) =>
          error?.type === 'literal_error' &&
          error.input === 'tool_invocations' &&
          error.loc?.[0] === 'query' &&
          error.loc?.[1] === 'breakdown'
      )
    ) {
      return getAccountGatewayUsageSummary({
        ...params,
        breakdowns: params.breakdowns.map((section) =>
          section === 'tool_invocations' ? 'tools' : section
        ),
      });
    }
  }
  if (!response.ok) {
    // A period outside the plan's analytics window is a plan fact, not a
    // failure, and the caller has to be able to tell them apart.
    const refused = await historyUnavailableError(response);
    if (refused) throw refused;
    throw new ApiError(
      'Failed to fetch account gateway usage summary',
      response.status
    );
  }
  return response.json();
}

export async function getAccountRateLimitReport(
  params: GatewayUsageSummaryParams = {}
): Promise<AccountRateLimitReportResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/gateway-usage/rate-limits${buildGatewayUsageQuery(params)}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch rate limit report');
  }
  return response.json();
}

/**
 * A console attention item the account has silenced.
 *
 * `fingerprint` is why the item was showing when it was dismissed; the item
 * comes back by itself when the reason changes.
 */
export interface AttentionDismissal {
  id: string;
  item_id: string;
  fingerprint: string;
  reason: 'expected' | 'snoozed' | 'fixed';
  snooze_until: string | null;
  dismissed_by_user_id: string | null;
  dismissed_by_username: string | null;
  created_at: string;
  /** Models one older answer accepted at $0 together, each with its own item. */
  zero_price_models?: { model: string; item_id: string }[];
}

/** Distinguishes "nothing is dismissed" from "this backend has no such API". */
export const DISMISSALS_UNSUPPORTED = 'unsupported' as const;

/**
 * Active dismissals, or `DISMISSALS_UNSUPPORTED` when the backend predates
 * the endpoint. A console pointed at an older instance must show its inbox
 * without dismiss controls rather than an error.
 */
export async function getAttentionDismissals(
  signal?: AbortSignal
): Promise<AttentionDismissal[] | typeof DISMISSALS_UNSUPPORTED> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/attention/dismissals',
    signal ? { signal, passive: true } : undefined
  );
  if (response.status === 404 || response.status === 405) {
    return DISMISSALS_UNSUPPORTED;
  }
  if (!response.ok) {
    throw new Error('Failed to fetch attention dismissals');
  }
  const body = await response.json();
  return (body?.items || []) as AttentionDismissal[];
}

/** One notify rule's hits over the summary window (#959). */
export interface PolicyNoticeRuleSummary {
  rule_id: string;
  rule_description?: string | null;
  target: 'model.request' | 'model.response' | string;
  count: number;
  /** Newest hit id; a new hit changes it and brings a dismissed card back. */
  last_hit_id: string;
  last_hit_at: string;
  /** Secret-redacted, at most 280 characters; null when redaction failed. */
  last_excerpt?: string | null;
  last_user_id?: string | null;
  last_username?: string | null;
  last_display_name?: string | null;
  /** Classifier scan time of the newest hit, when a classifier ran. */
  last_latency_ms?: number | null;
  last_cache_hit?: boolean | null;
}

/** Deny hits sharing one rule, classifier category and agent. */
export interface PolicyBlockSummary {
  rule_id: string;
  rule_description?: string | null;
  target: string;
  classifier_name?: string | null;
  category?: string | null;
  agent_ref?: string | null;
  count: number;
  last_hit_id: string;
  last_hit_at: string;
  last_latency_ms?: number | null;
  last_cache_hit?: boolean | null;
  avg_latency_ms?: number | null;
}

export interface PolicyNoticeSummary {
  days: number;
  rules: PolicyNoticeRuleSummary[];
  /** Filled only when requested with `includeBlocks`. */
  blocks?: PolicyBlockSummary[];
}

/** Notify rule hits grouped by rule, for the Attention page. */
export async function getPolicyNoticeSummary(
  days = 7,
  options: { includeBlocks?: boolean } = {}
): Promise<PolicyNoticeSummary> {
  const blocks = options.includeBlocks ? '&include_blocks=true' : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/notices/summary?days=${encodeURIComponent(String(days))}${blocks}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch rule notices');
  }
  return (await response.json()) as PolicyNoticeSummary;
}

export async function dismissAttentionItem(
  itemId: string,
  body: {
    fingerprint: string;
    reason: 'expected' | 'snoozed' | 'fixed';
    snooze_days?: number;
  }
): Promise<AttentionDismissal> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/attention/dismissals/${encodeURIComponent(itemId)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok) {
    // The status tells a refusal (nothing written) from an unknown outcome.
    throw Object.assign(new Error('Failed to dismiss item'), {
      status: response.status,
    });
  }
  return response.json();
}

/** Where an answer to a supervised worker was sent. */
export interface WorkerAnswerReceipt {
  item_id: string;
  /** Null when the answer was only recorded and went to no session. */
  delivered_to: {
    kind: 'worker' | 'parent';
    session_id: string;
    name: string | null;
    alias?: string | null;
    agent?: string | null;
  } | null;
  /** A note only when no managed agent can take a prompt for the session. */
  delivery: 'prompt' | 'note';
  /** The prompt waits for the running turn or for a reconnect. */
  queued: boolean;
  /** Why it is queued, or why it is a note. */
  reason: string | null;
  /** The state of the stored prompt or note, or "recorded" without one. */
  state: string;
  /** What the answer did next. Missing on a server without plans. */
  continuation?: ContinuationReceipt | null;
}

/**
 * Answer the question a worker declared, naming the exact declaration.
 * `continueWith` is one of the ways the item lists; without it the server
 * takes its default. A repeat sends nothing and returns the first receipt.
 */
export async function answerWorkerQuestion(
  spawnId: string,
  outcomeId: string,
  answer: string,
  continueWith?: ContinueWith | null
): Promise<WorkerAnswerReceipt> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/console/inbox/workers/${encodeURIComponent(spawnId)}/answer`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        answer,
        outcome_id: outcomeId,
        ...(continueWith && {
          continue_with: {
            action: continueWith.action,
            session_id: continueWith.session_id ?? null,
          },
        }),
      }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail: unknown = body?.detail;
    const told =
      detail && typeof detail === 'object' && !Array.isArray(detail)
        ? (detail as {
            code?: unknown;
            message?: unknown;
            continuation?: unknown;
          })
        : null;
    const message = typeof detail === 'string' ? detail : told?.message;
    throw Object.assign(
      new Error(typeof message === 'string' ? message : 'Answer not sent.'),
      {
        status: response.status,
        code: typeof told?.code === 'string' ? told.code : undefined,
        // What was tried, when the answer reached nobody.
        continuation: told?.continuation ?? null,
      }
    );
  }
  return response.json();
}

export async function restoreAttentionItem(itemId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/attention/dismissals/${encodeURIComponent(itemId)}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    throw Object.assign(new Error('Failed to restore item'), {
      status: response.status,
    });
  }
}

export type CostUsageBreakdown =
  'models' | 'flows' | 'sessions' | 'tools' | 'days' | 'imported';

export async function getCostAnalyticsSummary(
  params: GatewayUsageSummaryParams & {
    projection?:
      | 'headline'
      | 'sections'
      | 'attribution'
      | 'comparison'
      | 'subscription'
      | 'pricing';
    breakdowns?: CostUsageBreakdown[];
    sessionPage?: SessionPage;
    /** A comparison window; its totals come back as `previous`. */
    compareStartDate?: string;
    compareEndDate?: string;
  } = {}
): Promise<CostAnalyticsSummaryResponse> {
  const query = new URLSearchParams(buildGatewayUsageQuery(params));
  if (params.projection) query.set('projection', params.projection);
  params.breakdowns?.forEach((name) => query.append('breakdown', name));
  appendSessionPage(query, params.sessionPage);
  if (params.compareStartDate && params.compareEndDate) {
    query.set('compare_start_date', params.compareStartDate);
    query.set('compare_end_date', params.compareEndDate);
  }
  const url = `${REST_API_PREFIX}/cost/summary?${query}`;
  const summary = await cachedCostRead(url, params.endDate, async () => {
    const response = await fetchWithAuth(url);
    if (!response.ok) {
      const refused = await historyUnavailableError(response);
      if (refused) throw refused;
      throw new ApiError(
        'Failed to fetch cost analytics summary',
        response.status
      );
    }
    return (await response.json()) as CostAnalyticsSummaryResponse;
  });
  // When the numbers were read from the server, not when the cache answered.
  summary.fetched_at = new Date(
    costReadFetchedAt(url) ?? Date.now()
  ).toISOString();
  return summary;
}

export type CostGranularity = 'day' | 'week' | 'month';
/** The Overview Usage card also asks for hours (Today); the Spend chart does not. */
export type CostSeriesGranularity = CostGranularity | 'hour';

/**
 * Gateway spend per UTC bucket; `date` is the bucket start (YYYY-MM-DD, or a
 * full UTC timestamp for hour buckets).
 */
export interface CostTimeseriesResponse {
  period_start: string;
  period_end: string;
  granularity: CostSeriesGranularity;
  buckets: GatewayUsageByDay[];
}

/** Spend chart series. The server caps a window at 366 days (7 for hours). */
export async function getCostTimeseries(params: {
  startDate: string;
  endDate: string;
  granularity: CostSeriesGranularity;
  includeSubscriptionFees?: boolean;
}): Promise<CostTimeseriesResponse> {
  const query = new URLSearchParams({
    start_date: params.startDate,
    end_date: params.endDate,
    granularity: params.granularity,
  });
  if (params.includeSubscriptionFees)
    query.set('include_subscription_fees', 'true');
  const url = `${REST_API_PREFIX}/cost/timeseries?${query}`;
  return cachedCostRead(url, params.endDate, async () => {
    const response = await fetchWithAuth(url);
    if (!response.ok) {
      const refused = await historyUnavailableError(response);
      if (refused) throw refused;
      throw new ApiError('Failed to fetch spend over time', response.status);
    }
    return (await response.json()) as CostTimeseriesResponse;
  });
}

/** Gateway accounting self-check for the account (last `hours` hours). */
export async function getCostHealth(hours = 24): Promise<CostHealthResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/health?hours=${encodeURIComponent(String(hours))}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch accounting health');
  }
  return response.json();
}

/** One execution that contributed to an issue's cost (#958). */
export interface IssueCostExecution {
  execution_id: string;
  flow_id: string;
  flow_name: string;
  status: string;
  link: string;
  pr_url: string | null;
  estimated_cost: number | null;
  total_tokens: number;
  start_time: string;
  end_time: string | null;
}

/**
 * How much of a cost bucket's runs carried an execution cost estimate
 * (#1057). Coverage is about execution-cost availability, never invoice
 * accuracy: `complete` means every run was priced (an explicit zero counts
 * as priced), `unknown` means none was.
 */
export type CostCoverage = 'complete' | 'partial' | 'unknown';

/** The cost-coverage fields every issue row, summary and bucket carries. */
export interface IssueCostCoverage {
  /** Subtotal of the priced runs only; not total spend. */
  estimated_cost: number;
  cost_coverage: CostCoverage;
  known_cost_run_count: number;
  unknown_cost_run_count: number;
  /** estimated_cost when coverage is complete, null otherwise. */
  attributed_cost_usd: number | null;
}

/** One tracker issue with summed cost and cycle-time milestones. */
export interface ReadinessGateEvidence {
  name: string;
  state: 'pass' | 'fail' | 'unknown';
  source: string;
  reason: string | null;
  retrieved_at: string;
}
export interface ReadinessObservation {
  observation_id: string;
  repository: string;
  pr_id: number;
  source_sha: string | null;
  target_sha: string | null;
  policy_version: string | null;
  scope: string;
  started_at: string;
  completed_at: string;
  state: string;
  coverage: string;
  gates: ReadinessGateEvidence[];
}

export interface IssueCostRow extends IssueCostCoverage {
  id: string;
  tracker_id: string;
  tracker_name: string;
  tracker_type: string;
  issue_key: string;
  issue_id: string | null;
  title: string | null;
  issue_url: string | null;
  pr_url: string | null;
  project_id: string | null;
  project_name: string | null;
  total_tokens: number;
  run_count: number;
  failed_run_count: number;
  first_event_at: string | null;
  pr_opened_at: string | null;
  approved_at: string | null;
  merged_at: string | null;
  first_event_to_pr_opened_hours: number | null;
  pr_opened_to_approved_hours: number | null;
  approved_to_merged_hours: number | null;
  /** forge (the PR's own created_at), bind or run_end; null without a PR. */
  pr_opened_at_source: string | null;
  /** The tracker's estimate; null when the tracker states none. */
  estimate_hours: number | null;
  estimate_hours_source: string | null;
  estimate_points: number | null;
  estimate_points_source: string | null;
  ticket_created_at?: string | null;
  first_ready_observed_at?: string | null;
  ticket_to_observed_ready_hours?: number | null;
  readiness_scope?: string | null;
  readiness_policy_version?: string | null;
  latest_readiness_state?: string;
  latest_readiness_coverage?: string;
  latest_readiness_observed_at?: string | null;
  forge_coverage?: string;
  readiness_unknown_reasons?: string[];
  readiness_observation_started_at?: string | null;
  readiness_observation_completed_at?: string | null;
  readiness_observations?: ReadinessObservation[];
  first_ready_observation_id?: string | null;
}

export interface IssueCostSummary extends IssueCostCoverage {
  id: string | null;
  name: string;
  issue_count: number;
  total_tokens: number;
  run_count: number;
  failed_run_count: number;
}

export interface IssueCostReport {
  start: string | null;
  end: string | null;
  project_id: string | null;
  flow_id: string | null;
  issues: IssueCostRow[];
  /** Issues in the filter before paging; `issues` is one page of them. */
  total_issues?: number | null;
  offset?: number;
  by_project: IssueCostSummary[];
  by_flow: IssueCostSummary[];
  unassigned: IssueCostCoverage & {
    total_tokens: number;
    run_count: number;
    failed_run_count: number;
    /** Filled by the JSON export only; the report carries the totals. */
    executions: IssueCostExecution[];
  };
  truncated: boolean;
}

export interface IssueCostFilter {
  startDate?: string | null;
  endDate?: string | null;
  projectId?: string | null;
  flowId?: string | null;
}

function issueCostQuery(filter: IssueCostFilter): URLSearchParams {
  const query = new URLSearchParams();
  if (filter.startDate) query.set('start_date', filter.startDate);
  if (filter.endDate) query.set('end_date', filter.endDate);
  if (filter.projectId) query.set('project_id', filter.projectId);
  if (filter.flowId) query.set('flow_id', filter.flowId);
  return query;
}

/** One page of issue rows, sorted on the server. */
export interface IssueCostPage {
  limit: number;
  offset: number;
  sort?: string;
  order?: 'asc' | 'desc';
}

/**
 * Issue-level cost and cycle time for one filter. With `page`, `issues` is
 * that page and `total_issues` the count; the summaries cover everything.
 */
export async function getIssueCosts(
  filter: IssueCostFilter = {},
  page?: IssueCostPage
): Promise<IssueCostReport> {
  const params = issueCostQuery(filter);
  if (page) {
    params.set('limit', String(page.limit));
    params.set('offset', String(page.offset));
    if (page.sort) params.set('sort', page.sort);
    if (page.order) params.set('order', page.order);
  }
  const query = params.toString();
  const response = await fetchWithAuth(
    query
      ? `${REST_API_PREFIX}/cost/by-issue?${query}`
      : REST_API_PREFIX + '/cost/by-issue'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch cost per issue');
  }
  return response.json();
}

export type WorkItemKind = 'issue' | 'pull_request';

/** One agent, flow, model or user that drove a work item's spend. */
export interface WorkItemSlice {
  key: string;
  label: string;
  estimated_cost: number;
  total_tokens: number;
  request_count: number;
}

/** One issue or pull request inside a work item group. */
export interface WorkItemRef {
  kind: WorkItemKind;
  key: string;
  title: string | null;
  url: string | null;
  state: string | null;
  estimated_cost: number;
  total_tokens: number;
  request_count: number;
}

/** An issue with the pull requests that implement or reference it. */
export interface WorkItemGroup {
  key: string;
  kind: WorkItemKind;
  title: string | null;
  url: string | null;
  estimated_cost: number;
  partial: boolean;
  total_tokens: number;
  request_count: number;
  execution_count: number;
  session_count: number;
  items: WorkItemRef[];
  agents: WorkItemSlice[];
  flows: WorkItemSlice[];
  models: WorkItemSlice[];
  users: WorkItemSlice[];
}

export interface WorkItemCostReport {
  period_start: string;
  period_end: string;
  groups: WorkItemGroup[];
  total_groups: number;
  estimated_cost: number;
  total_tokens: number;
  truncated: boolean;
  split_rule: string;
}

/**
 * Spend per work item: issues grouped with their pull requests, counting
 * every flow run and agentic session that worked on them.
 */
export async function getWorkItemCosts(
  params: {
    startDate?: string | null;
    endDate?: string | null;
    limit?: number;
    offset?: number;
  } = {}
): Promise<WorkItemCostReport> {
  const query = new URLSearchParams();
  if (params.startDate) query.set('start_date', params.startDate);
  if (params.endDate) query.set('end_date', params.endDate);
  if (params.limit) query.set('limit', String(params.limit));
  if (params.offset) query.set('offset', String(params.offset));
  const suffix = query.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/work-items${suffix ? `?${suffix}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch cost per work item');
  }
  return response.json();
}

/** Executions that contributed to one issue row. */
export async function getIssueCostExecutions(
  rollupId: string,
  flowId?: string | null
): Promise<IssueCostExecution[]> {
  const query = flowId ? `?flow_id=${encodeURIComponent(flowId)}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/by-issue/${encodeURIComponent(rollupId)}/executions${query}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch the executions of this issue');
  }
  return response.json();
}

/** Executions in the unassigned bucket of the current filter. */
export async function getUnassignedIssueCostExecutions(
  filter: IssueCostFilter = {}
): Promise<IssueCostExecution[]> {
  const query = issueCostQuery(filter).toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/by-issue/unassigned/executions${query ? `?${query}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch the unassigned executions');
  }
  return response.json();
}

/** CSV or JSON export of the issue rows for the current filter. */
export async function exportIssueCosts(
  format: 'csv' | 'json',
  filter: IssueCostFilter = {}
): Promise<Blob> {
  const query = issueCostQuery(filter);
  query.set('format', format);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/by-issue/export?${query.toString()}`
  );
  if (!response.ok) {
    throw new Error('Failed to export cost per issue');
  }
  return response.blob();
}

export async function getToolUsageStats(
  params: GatewayUsageSummaryParams = {},
  options: {
    /**
     * False drops `usage_by_agent` from every row: the Tools list prints
     * per-tool totals only, and the breakdown is most of the payload (#1695).
     */
    includeAgents?: boolean;
  } = {}
): Promise<ToolUsageStatsResponse> {
  let query = buildGatewayUsageQuery(params);
  if (options.includeAgents === false) {
    query += `${query ? '&' : '?'}include_agents=false`;
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tools/stats${query}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch tool usage stats');
  }
  return response.json();
}

export async function getAIModelPricing(
  modelId: string
): Promise<AIModelPricingResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}/pricing`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch model pricing');
  }
  return response.json();
}

/**
 * Read the provider's published price for a model. Returns numbers to confirm;
 * nothing is stored until somebody saves an override.
 */
export async function fetchAIModelPricingFromProvider(
  modelId: string
): Promise<AIModelPriceQuote> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}/pricing/fetch`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(
        errorData,
        'Failed to fetch a price from the provider'
      )
    );
  }
  return response.json();
}

/**
 * Model price overrides, or nothing when the plan does not include them.
 *
 * `passive` is for the loaders that read this list to decorate a page the
 * reader did not open for pricing (the attention rules, the cost summary).
 * On a plan without the `price_overrides` capability the endpoint answers
 * 402; a passive caller gets an empty list instead of an exception and the
 * account is never shown an upgrade dialog it did not ask for. An active
 * caller (the override editor) still throws, because there the 402 is the
 * answer to something the reader just clicked.
 */
export async function getModelPriceOverrides(options?: {
  modelAlias?: string;
  activeOnly?: boolean;
  passive?: boolean;
}): Promise<ModelPriceOverride[]> {
  const params = new URLSearchParams();
  if (options?.modelAlias) params.set('model_alias', options.modelAlias);
  if (options?.activeOnly) params.set('active_only', 'true');
  const query = params.toString();
  // Nobody asked for a passive read: on a plan without custom prices it
  // would only answer 402, on every refresh.
  if (options?.passive && !(await customModelPricesReadable())) return [];
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/pricing-overrides${query ? `?${query}` : ''}`,
    { passive: options?.passive === true }
  );
  if (response.status === 402 && options?.passive) return [];
  if (!response.ok) {
    throw new Error('Failed to fetch model price overrides');
  }
  return response.json();
}

export async function createModelPriceOverride(
  data: ModelPriceOverrideCreate
): Promise<ModelPriceOverride> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/pricing-overrides',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to create model price override')
    );
  }
  return response.json();
}

export async function updateModelPriceOverride(
  id: string,
  data: ModelPriceOverrideUpdate
): Promise<ModelPriceOverride> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/pricing-overrides/${id}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update model price override')
    );
  }
  return response.json();
}

export async function deleteModelPriceOverride(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/pricing-overrides/${id}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    // A refused removal (403 on a read-only member, 404 on an override some
    // other tab already deleted) says why in the FastAPI `detail`; the reader
    // is standing in front of a confirm dialog and deserves that reason.
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to delete model price override')
    );
  }
}

export async function repriceCost(data: {
  start_date: string;
  end_date: string;
  only_unpriced?: boolean;
  dry_run?: boolean;
}): Promise<RepriceResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/reprice',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to reprice usage'));
  }
  return response.json();
}

export async function getRepriceJobStatus(
  jobId: string
): Promise<RepriceJobStatus> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/reprice/${encodeURIComponent(jobId)}`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Unable to check repricing status')
    );
  }
  return response.json();
}

export async function getProviderBillingConnections(options?: {
  passive?: boolean;
}): Promise<ProviderBillingConnection[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/provider-billing/connections',
    { passive: options?.passive === true }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch provider billing connections');
  }
  return response.json();
}

export async function createProviderBillingConnection(data: {
  provider: string;
  admin_api_key: string;
}): Promise<ProviderBillingConnection> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/provider-billing/connections',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(
        errorData,
        'Failed to create provider billing connection'
      )
    );
  }
  return response.json();
}

export async function deleteProviderBillingConnection(
  id: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/provider-billing/connections/${id}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    throw new Error('Failed to delete provider billing connection');
  }
}

export async function syncProviderBillingConnection(
  id: string
): Promise<unknown> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/provider-billing/connections/${id}/sync`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to sync provider billing')
    );
  }
  return response.json();
}

export async function getCostReconciliation(params: {
  startDate?: string;
  endDate?: string;
  provider?: string;
}): Promise<CostReconciliationResponse> {
  const query = new URLSearchParams();
  if (params.startDate) query.set('start_date', params.startDate);
  if (params.endDate) query.set('end_date', params.endDate);
  if (params.provider) query.set('provider', params.provider);
  const suffix = query.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/provider-billing/reconciliation${suffix ? `?${suffix}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch cost reconciliation');
  }
  return response.json();
}

export async function getAnthropicUsage(params: {
  startDate?: string;
  endDate?: string;
}): Promise<AnthropicUsageSummary> {
  const query = new URLSearchParams();
  if (params.startDate) query.set('start_date', params.startDate);
  if (params.endDate) query.set('end_date', params.endDate);
  const suffix = query.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/anthropic-usage${suffix ? `?${suffix}` : ''}`
  );
  if (response.status === 403) {
    throw await permissionErrorFromResponse(response);
  }
  if (!response.ok) {
    throw new Error('Failed to fetch Anthropic usage');
  }
  return response.json();
}

export async function saveAnthropicConnection(
  payload: AnthropicConnectionUpsert
): Promise<AnthropicConnection> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/anthropic-usage/connection',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to save the Anthropic connection')
    );
  }
  return response.json();
}

export async function deleteAnthropicConnection(): Promise<void> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/anthropic-usage/connection',
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to remove the Anthropic connection');
  }
}

export async function syncAnthropicUsage(): Promise<void> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/anthropic-usage/sync',
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to queue the Anthropic import')
    );
  }
}

export async function getCopilotUsage(params: {
  startDate?: string;
  endDate?: string;
}): Promise<CopilotUsageSummary> {
  const query = new URLSearchParams();
  if (params.startDate) query.set('start_date', params.startDate);
  if (params.endDate) query.set('end_date', params.endDate);
  const suffix = query.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/cost/copilot${suffix ? `?${suffix}` : ''}`
  );
  if (response.status === 403) {
    throw await permissionErrorFromResponse(response);
  }
  if (!response.ok) {
    throw new Error('Failed to fetch Copilot usage');
  }
  return response.json();
}

export async function saveCopilotConnection(
  payload: CopilotConnectionUpsert
): Promise<CopilotConnection> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/cost/copilot/connection',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to save the Copilot connection')
    );
  }
  return response.json();
}

export async function deleteCopilotConnection(): Promise<void> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/cost/copilot/connection',
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to remove the Copilot connection');
  }
}

export async function syncCopilotConnection(): Promise<void> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/cost/copilot/connection/sync',
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to queue the Copilot import')
    );
  }
}

/**
 * A single evidence-grounded "tool cost flag": Preloop's finding that an
 * agent's tool definition is wasting money. Surfaced by the Phase B detection
 * engine. The `tool_source` ("payload" | "mcp") is a HEURISTIC label and is
 * NOT authoritative. `disable_eligible` is false when the tool name is too
 * ambiguous for safe one-click disable (deferred phase).
 */
export interface ToolCostFlag {
  id: string;
  tool_name: string;
  tool_source: string; // heuristic label: "payload" | "mcp" (not authoritative)
  flag_kind: string;
  evidence: { claim?: string; [key: string]: unknown };
  estimated_weekly_cost: number;
  status: 'open' | 'dismissed' | 'snoozed';
  disable_eligible: boolean;
  window_start: string;
  window_end: string;
}

/**
 * Fetch open tool cost flags. The backend response shape is being finalized in
 * parallel, so accept EITHER a bare array OR an object envelope `{ flags: [...] }`
 * and normalize to an array. Dismissed flags are excluded by the default GET.
 */
export async function getToolCostFlags(): Promise<ToolCostFlag[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/tool-flags'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch tool cost flags');
  }
  const data = await response.json();
  // Defensive: check for `.flags` envelope first, then fall back to a bare array.
  if (data && Array.isArray(data.flags)) {
    return data.flags as ToolCostFlag[];
  }
  return Array.isArray(data) ? (data as ToolCostFlag[]) : [];
}

/** Dismiss a single tool cost flag. */
export async function dismissToolCostFlag(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/tool-flags/${id}/dismiss`,
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to dismiss tool cost flag')
    );
  }
}

/**
 * Optionally re-run tool cost flag detection. Returns the refreshed flags,
 * normalized the same way as {@link getToolCostFlags}. The endpoint is
 * optional; callers should degrade gracefully if it 404s.
 */
export async function refreshToolCostFlags(): Promise<ToolCostFlag[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/tool-flags/refresh',
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to refresh tool cost flags');
  }
  const data = await response.json();
  if (data && Array.isArray(data.flags)) {
    return data.flags as ToolCostFlag[];
  }
  return Array.isArray(data) ? (data as ToolCostFlag[]) : [];
}

/** One point of a repository's CI health series. */
export interface CiHealthPoint {
  at: string;
  success_rate: number | null;
  queue_p95_s: number | null;
  slowest_gate: string | null;
  slowest_gate_p95_s: number | null;
  runner_minutes: number | null;
  rerun_rate: number | null;
}

/** A ledger signature worth a look (regressed, flaky or open). */
export interface CiHealthFlake {
  id: string;
  framework: string | null;
  test: string | null;
  error: string | null;
  count: number | null;
  flaky: boolean | null;
  status: string | null;
  first_seen: string | null;
  last_seen: string | null;
  linked: string[] | null;
  repositories: string[] | null;
  jobs: string[] | null;
}

/** What a CI review flow cost and delivered over one window. */
export interface CiHealthValue {
  start: string;
  end: string;
  runs: { total: number; succeeded: number; failed: number; skipped: number };
  tokens: number;
  cost_usd_est: number;
  pull_requests_opened: number;
  pull_requests_merged: number;
  failures_fixed: number;
  failures_regressed: number;
  runner_minutes_saved_per_week_est: number | null;
  cost_per_merged_pull_request_usd_est: number | null;
  tokens_per_merged_pull_request: number | null;
}

/** GET /flows/{id}/ci-health. */
export interface FlowCiHealth {
  generated_at: string;
  days: number;
  first_run_at: string | null;
  last_run_at: string | null;
  ledger: { counts: Record<string, number>; flaky: number };
  repositories: Record<
    string,
    {
      latest: CiHealthPoint | null;
      prior: CiHealthPoint | null;
      series: CiHealthPoint[];
    }
  >;
  top_flakes: CiHealthFlake[];
  week: CiHealthValue;
  prior_week: CiHealthValue;
  pull_requests: Array<{
    url: string;
    state: string;
    opened_at: string | null;
    merged_at: string | null;
  }>;
}

/**
 * The CI health card of a flow that runs the ci_health_report collector.
 *
 * @returns The view, or null when the flow has no CI health ledger (404).
 */
export async function getFlowCiHealth(
  flowId: string,
  days = 7
): Promise<FlowCiHealth | null> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${encodeURIComponent(flowId)}/ci-health?days=${days}`
  );
  if (response.status === 404) {
    const body = await response.json();
    if (body?.detail === 'No CI health data for this flow') return null;
  }
  if (!response.ok) {
    throw new Error('Failed to fetch CI health');
  }
  return response.json();
}

export async function getFlowGatewayUsageSummary(
  flowId: string,
  params: GatewayUsageSummaryParams = {}
): Promise<FlowGatewayUsageSummaryResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${flowId}/gateway-usage/summary${buildGatewayUsageQuery(params)}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch flow gateway usage summary');
  }
  return response.json();
}

export async function getAccountGatewayUsageSearch(
  params: GatewayUsageSearchParams = {}
): Promise<AccountGatewayUsageSearchResponse> {
  const query = new URLSearchParams(buildGatewayUsageQuery(params));
  if (params.includeTotal !== true) query.set('include_total', 'false');
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/gateway-usage/search?${query}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch account gateway usage search results');
  }
  return response.json();
}

export async function getAccountRuntimeSessions(
  params: RuntimeSessionListParams & { includePromptPreviews?: boolean } = {},
  signal?: AbortSignal
): Promise<AccountRuntimeSessionListResponse> {
  const { query, includePromptPreviews, ...filters } = params;
  const search = buildRuntimeSessionListQuery(
    filters,
    query ? true : includePromptPreviews
  );
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions${search}`,
    query
      ? {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ query }),
          ...(signal && { signal, passive: true }),
        }
      : undefined
  );
  if (!response.ok) {
    throw new Error('Failed to fetch sessions');
  }
  return response.json();
}

/** Find by identity and captured content, returning family context in one read. */
export async function findRuntimeSessions(
  params: RuntimeSessionListParams = {},
  signal?: AbortSignal
): Promise<AccountRuntimeSessionListResponse> {
  const started = performance.now();
  const body = Object.fromEntries(
    new URLSearchParams(buildRuntimeSessionListQuery(params))
  );
  delete body.include_related;
  if (params.sessionIds)
    (body as Record<string, unknown>).session_ids = params.sessionIds;
  for (const key of ['limit', 'offset']) {
    if (key in body) (body as Record<string, unknown>)[key] = Number(body[key]);
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/find`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    }
  );
  let result: AccountRuntimeSessionListResponse | undefined;
  try {
    if (!response.ok) throw new Error('Failed to find sessions');
    result = (await response.json()) as AccountRuntimeSessionListResponse;
    return result;
  } finally {
    measureSession('find', started, {
      scope: params.agent ? 'agent' : params.sessionIds ? 'scoped' : 'account',
      status: response.status,
      count: result?.items?.length,
    });
  }
}

export interface SessionSearchParams {
  query: string;
  mode?: SessionSearchMode;
  startDate?: string;
  endDate?: string;
  limit?: number;
  offset?: number;
  maxSnippetsPerSession?: number;
  signal?: AbortSignal;
}

/**
 * Ranked search over session content.
 *
 * POST, not GET, and deliberately: the query is whatever an operator is
 * hunting for in their own transcripts, and a request body keeps that text out
 * of every proxy and access log between here and the server.
 *
 * The filter block rejects unknown keys server side, so only the filters the
 * contract names are sent. The list page's source type filter is not one of
 * them (the corpus carries source kinds of turns, not of sessions), so it is
 * not a field on this params type and is never forwarded.
 */
export async function searchRuntimeSessions(
  params: SessionSearchParams
): Promise<SessionSearchResponse> {
  const filters: Record<string, string> = {};
  if (params.startDate) {
    filters.start_date = params.startDate;
  }
  if (params.endDate) {
    filters.end_date = params.endDate;
  }
  const body: Record<string, unknown> = {
    query: params.query,
    mode: params.mode ?? 'keyword',
    filters,
  };
  if (typeof params.limit === 'number') {
    body.limit = params.limit;
  }
  if (typeof params.offset === 'number') {
    body.offset = params.offset;
  }
  if (typeof params.maxSnippetsPerSession === 'number') {
    body.max_snippets_per_session = params.maxSnippetsPerSession;
  }

  const response = await fetchWithAuth(
    REST_API_PREFIX + '/runtime-sessions/search',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal: params.signal,
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to search session content')
    );
  }
  return response.json();
}

export async function getAccountAgents(
  params: ManagedAgentListParams = {},
  signal?: AbortSignal
): Promise<AccountManagedAgentListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents${buildManagedAgentListQuery(params)}`,
    signal ? { signal, passive: true } : undefined
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch managed agents', response.status);
  }
  return response.json();
}

export async function getAccountAgent(
  agentId: string,
  params: {
    start_date?: string;
    end_date?: string;
    /**
     * Optional sections to include (`usage_by_model`, `activity`,
     * `sessions`). Omitted: all of them. Empty: the header only.
     */
    include?: Array<'usage_by_model' | 'activity' | 'sessions' | 'aggregate'>;
    /** Identity and explicitly selected sections, without historical summary totals. */
    lightweight?: boolean;
    session_limit?: number;
    session_offset?: number;
  } = {},
  signal?: AbortSignal
): Promise<ManagedAgentDetailResponse> {
  const queryParams = new URLSearchParams();
  if (params.start_date) queryParams.set('start_date', params.start_date);
  if (params.end_date) queryParams.set('end_date', params.end_date);
  if (params.include) queryParams.set('include', params.include.join(','));
  if (params.lightweight) queryParams.set('lightweight', 'true');
  if (params.session_limit)
    queryParams.set('session_limit', String(params.session_limit));
  if (params.session_offset)
    queryParams.set('session_offset', String(params.session_offset));
  const queryStr = queryParams.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}${queryStr ? `?${queryStr}` : ''}`,
    signal ? { signal, cache: 'no-store', passive: true } : undefined
  );
  if (!response.ok) {
    throw new Error('Failed to fetch managed agent');
  }
  return response.json();
}

/** One config file a user edits by hand to route an agent through Preloop. */
export interface AgentManualSetupFile {
  path: string;
  format: 'json' | 'toml' | string;
  /** False when the file has to be created rather than merged into. */
  exists: boolean;
  merge: Record<string, unknown>;
  remove?: string[] | null;
  /** Where a container's file probably lives on its host, when known. */
  host_source?: string | null;
  label?: string | null;
  reason?: string | null;
}

/**
 * The config change for one agent. Every secret is the literal placeholder
 * `<AGENT_KEY>` (`<AGENT_KEY_LAST_20>` for the key's last 20 characters).
 */
export interface AgentManualSetupInstructions {
  files?: AgentManualSetupFile[] | null;
  env?: Record<string, string> | null;
  settings_flag?: string | null;
  limitations?: string[] | null;
}

export interface AgentManualSetupPending {
  enrollment_id: string;
  status: string;
  created_at: string;
  expires_at: string | null;
}

export interface AgentManualSetupResponse {
  agent_id: string;
  agent_kind: string | null;
  display_name: string;
  /** The setup that is waiting for local configuration, if there is one. */
  pending: AgentManualSetupPending | null;
  /** Null when the agent type has no manual setup yet. */
  instructions: AgentManualSetupInstructions | null;
  resume_command: string;
}

/** What cancelling a pending setup removed. */
export interface AgentOnboardingCleanupRemoved {
  credentials: number;
  ai_models: number;
  agent: 'deleted' | 'decommissioned' | 'kept' | string;
}

export interface AgentPendingEnrollmentCancelResponse {
  enrollment: { id: string; status: string; [key: string]: unknown };
  removed: AgentOnboardingCleanupRemoved;
}

/**
 * The config change a user applies by hand for one agent, and the pending
 * setup it belongs to when there is one.
 * GET /api/v1/agents/{agentId}/manual-setup
 */
export async function getAgentManualSetup(
  agentId: string
): Promise<AgentManualSetupResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/manual-setup`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new ApiError(
      extractErrorMessage(errorData, 'Failed to load manual setup'),
      response.status
    );
  }
  return response.json();
}

/**
 * Cancel a setup that is waiting for local configuration and remove what its
 * onboarding created. Rejects with an `ApiError` of status 409 when the setup
 * is no longer pending.
 * POST /api/v1/agents/{agentId}/enrollments/{enrollmentId}/cancel
 */
export async function cancelAgentPendingEnrollment(
  agentId: string,
  enrollmentId: string
): Promise<AgentPendingEnrollmentCancelResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(
      agentId
    )}/enrollments/${encodeURIComponent(enrollmentId)}/cancel`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new ApiError(
      extractErrorMessage(errorData, 'Failed to cancel the pending setup'),
      response.status
    );
  }
  return response.json();
}

export async function getAgentOffboardFlows(
  agentId: string,
  agentCursor?: string
): Promise<import('./types').OffboardFlowPlan> {
  const query = agentCursor
    ? `?agent_cursor=${encodeURIComponent(agentCursor)}`
    : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/offboard-flows${query}`
  );
  if (!response.ok) throw new Error('Could not load affected flows.');
  return response.json();
}

export async function updateAccountAgent(
  agentId: string,
  payload: ManagedAgentUpdateRequest
): Promise<ManagedAgentSummary> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/agents/${agentId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    // Same message as before; the status lets a reviewed save spot a conflict.
    throw new ApiError(
      extractErrorMessage(
        await response.json().catch(() => ({})),
        'Failed to update managed agent'
      ),
      response.status
    );
  }
  return response.json();
}

/** Confirm an agent as your own, so it can use your private servers. */
export async function confirmAgentPrivateServers(
  agentId: string
): Promise<ManagedAgentPrivateServers> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/private-servers`,
    { method: 'POST' }
  );
  if (!response.ok)
    throw new ApiError(
      extractErrorMessage(
        await response.json().catch(() => ({})),
        'Could not confirm this agent'
      ),
      response.status
    );
  return response.json();
}

export async function removeAccountAgent(
  agentId: string,
  { detachSubscriptions = false }: { detachSubscriptions?: boolean } = {}
): Promise<{ message: string }> {
  const query = detachSubscriptions ? '?detach_subscriptions=true' : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}${query}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === 'string'
        ? body.detail
        : 'Failed to remove managed agent'
    );
  }
  return response.json();
}

export interface CreateManagedAgentRequest {
  owner_user_id?: string;
  tool_set_id?: string;
  display_name: string;
  description?: string;
}

/**
 * Register a custom agent that the CLI cannot auto-discover (e.g. a hosted
 * LangGraph or custom SDK agent). Returns the managed agent summary.
 * POST /api/v1/agents
 */
export async function createManagedAgent(
  payload: CreateManagedAgentRequest
): Promise<ManagedAgentSummary> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/agents', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to register custom agent')
    );
  }
  return response.json();
}

export interface UpdateManagedAgentRequest {
  display_name?: string;
  tags?: Record<string, string>;
}

/**
 * Update a managed agent's display name and/or tags after registration.
 * PATCH /api/v1/agents/{agentId}
 *
 * The registration endpoint (POST /api/v1/agents) accepts only
 * {display_name, description}; tags are set here in a follow-up PATCH. Tags are
 * a flat string->string map (e.g. {env: "prod", db: "true"}). Returns the
 * updated managed agent summary.
 */
export async function updateManagedAgent(
  agentId: string,
  payload: UpdateManagedAgentRequest
): Promise<ManagedAgentSummary> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/agents/${agentId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update managed agent')
    );
  }
  return response.json();
}

export interface ManagedAgentCredentialCreateRequest {
  name: string;
  description?: string;
  scopes?: string[];
  expires_in_days?: number | null;
}

export interface ManagedAgentCredentialSummary {
  tool_set_name?: string | null;
  api_key_id?: string;
  tool_set_id?: string | null;
  id: string;
  name: string;
  scopes: string[];
  key_prefix?: string | null;
  status: string;
  created_at: string;
  last_issued_at?: string;
  last_used_at?: string | null;
  expires_at?: string | null;
}

export interface ManagedAgentCredentialCreateResult {
  // The credential summary metadata (durable record).
  credential: ManagedAgentCredentialSummary;
  // The presented token. Shown ONCE and cannot be recovered afterwards.
  token: string;
}

/**
 * Mint a durable gateway credential for a managed agent. The returned token is
 * presented a single time and cannot be retrieved again.
 * POST /api/v1/agents/{agentId}/credentials
 */
export async function createManagedAgentCredential(
  agentId: string,
  payload: ManagedAgentCredentialCreateRequest
): Promise<ManagedAgentCredentialCreateResult> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}/credentials`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to mint agent credential')
    );
  }
  return response.json();
}

interface ManagedAgentCredentialFirstUse {
  agent_id: string;
  owner_user_id: string;
  credential_id: string;
  api_key_id: string;
  last_issued_at: string;
  model_succeeded: boolean;
  mcp_succeeded: boolean;
}

/** Older servers have no first-use proof. Distinguish that from lost access. */
export async function getManagedAgentCredentialFirstUse(
  agentId: string,
  credentialId: string,
  signal: AbortSignal
): Promise<ManagedAgentCredentialFirstUse | 'denied' | 'unknown'> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/credentials/${encodeURIComponent(credentialId)}/first-use`,
    { signal, cache: 'no-store', passive: true }
  );
  if (response.status === 401 || response.status === 403) return 'denied';
  if (response.status !== 200) return 'unknown';
  const data = await response.json().catch(() => null);
  if (
    !data?.agent_id ||
    !data.owner_user_id ||
    !data.credential_id ||
    !data.api_key_id ||
    !data.last_issued_at ||
    typeof data.model_succeeded !== 'boolean' ||
    typeof data.mcp_succeeded !== 'boolean'
  )
    return 'unknown';
  return data;
}

/** List metadata only; the full key is never returned by this endpoint. */
export async function listManagedAgentCredentials(
  agentId: string
): Promise<ManagedAgentCredentialSummary[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/credentials`
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(body, 'Could not load agent credentials')
    );
  }
  return response.json();
}

/** Revoke a durable agent credential and return its updated metadata. */
export async function revokeManagedAgentCredential(
  agentId: string,
  credentialId: string
): Promise<ManagedAgentCredentialSummary> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/credentials/${encodeURIComponent(credentialId)}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(body, 'Could not revoke agent credential')
    );
  }
  return response.json();
}

export interface ManagedAgentModelBindingSyncItem {
  ai_model_id: string;
  binding_type?: string;
  config_key: string;
  gateway_alias: string;
  is_primary?: boolean;
  status?: string;
}

export interface ManagedAgentModelBindingSyncRequest {
  bindings: ManagedAgentModelBindingSyncItem[];
}

/**
 * Replace the explicit AI model bindings for a managed agent. This is the set
 * of gateway-enabled models the agent is allowed to route through Preloop.
 * PUT /api/v1/agents/{agentId}/model-bindings
 * Returns the persisted binding summaries.
 */
export async function replaceManagedAgentModelBindings(
  agentId: string,
  payload: ManagedAgentModelBindingSyncRequest
): Promise<ManagedAgentModelBindingSummary[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}/model-bindings`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to set agent model bindings')
    );
  }
  return response.json();
}

/** Read a sender-bound receipt. A missing record never triggers a write. */
export async function getControlReceipt(
  agentId: string,
  sessionId: string,
  requestId: string
): Promise<AgentControlReceipt | null> {
  const params = new URLSearchParams({ target_session_id: sessionId });
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/receipts/${encodeURIComponent(requestId)}?${params}`,
    { cache: 'no-store' }
  );
  if (!response.ok) throw new ControlRequestError(response.status);
  return response.json();
}

/** Keep admission refusals distinct from an interrupted or ambiguous reply. */
export class ControlRequestError extends Error {
  constructor(
    public readonly status: number,
    message = 'Could not check delivery',
    public readonly code?: string
  ) {
    super(message);
  }
}

export async function getAgentControlCommandStatus(
  agentId: string,
  commandId: string
): Promise<{
  runtime_session_id?: string | null;
  terminal: boolean;
  delivery_state: string;
  prompt_delivery?: 'queued' | 'sent';
  last_error?: string | null;
}> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/commands/${encodeURIComponent(commandId)}`
  );
  if (!response.ok) throw new Error('Could not confirm command delivery');
  return response.json();
}

export interface TalkStartOptions {
  capabilities: Record<string, boolean | string>;
  version?: string;
  default_directory?: string;
  projects: { project_id?: string; name: string; path: string }[];
  recent_directories: string[];
}

export async function getTalkStartOptions(
  agentId: string
): Promise<TalkStartOptions> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/start-options`
  );
  if (!response.ok)
    throw new Error(
      'Could not check sidecar capabilities. Retry before sending.'
    );
  return response.json();
}

export async function getAgentWorkingDirectories(
  agentId: string
): Promise<string[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/directories`
  );
  if (!response.ok) return [];
  const data: unknown = await response.json();
  return Array.isArray(data)
    ? data.filter((value): value is string => typeof value === 'string')
    : [];
}

export async function sendAgentControlCommand(
  agentId: string,
  payload: AgentControlCommandRequest,
  signal?: AbortSignal
): Promise<AgentControlCommandResponse> {
  const url = `${REST_API_PREFIX}/agents/${agentId}/control/commands`;
  const response = await ownerConsentRequest(fetchWithAuth, url, {
    signal,
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });

  if (response.ok) {
    return response.json().catch(() => ({}));
  }

  const errorData = await response.json().catch(() => ({}));
  const error = new Error(
    extractErrorMessage(errorData, 'Failed to send Agent Control command')
  ) as Error & { code?: string };
  // A routing refusal names its reason (`terminal_session`), so the caller
  // can resend the line by the route the server asked for.
  const detail = (errorData as { detail?: unknown }).detail;
  if (detail && typeof detail === 'object') {
    const code = (detail as { code?: unknown }).code;
    if (typeof code === 'string') error.code = code;
  }
  throw error;
}

/**
 * Send a prompt (remote-control-api §2). A follow-up is always a prompt: the
 * server starts it now (`delivery: 'immediate'`) or holds it until the turn
 * ends or the agent reconnects (`delivery: 'queued'`), never a note.
 */
export async function sendAgentControlPrompt(
  agentId: string,
  payload: AgentControlCommandRequest & { attachment_ids?: string[] }
): Promise<AgentControlCommandResponse> {
  const url = `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/prompts`;
  const response = await ownerConsentRequest(fetchWithAuth, url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (response.ok) return response.json().catch(() => ({}));
  const errorData = await response.json().catch(() => ({}));
  throw new ControlRequestError(
    response.status,
    extractErrorMessage(errorData, 'Failed to send the prompt'),
    errorData?.detail?.code
  );
}

/** Change the model or mode of a session (remote-control-api §3). */
export async function sendAgentControlSetting(
  agentId: string,
  payload: {
    type: 'set_model' | 'set_mode';
    runtime_session_id?: string | null;
    model?: string;
    mode?: string;
  }
): Promise<AgentControlCommandResponse> {
  const url = `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/commands`;
  const response = await fetchWithAuth(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (response.ok) return response.json().catch(() => ({}));
  const errorData = await response.json().catch(() => ({}));
  throw new Error(
    extractErrorMessage(errorData, `Could not apply ${payload.type}`)
  );
}

/** An uploaded attachment, referenced by id from a prompt. */
export interface AgentControlAttachment {
  attachment_id: string;
  filename: string;
  content_type: string;
  size: number;
}

/** Upload one file for the next prompt (remote-control-api §4). */
export async function uploadAgentControlAttachment(
  agentId: string,
  file: File
): Promise<AgentControlAttachment> {
  const form = new FormData();
  form.append('file', file, file.name);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/attachments`,
    { method: 'POST', body: form }
  );
  if (response.ok) return response.json();
  const errorData = await response.json().catch(() => ({}));
  throw new Error(
    extractErrorMessage(errorData, `Could not upload ${file.name}`)
  );
}

/** One prompt waiting for the running turn or for the agent to reconnect. */
export interface QueuedPrompt {
  command_id: string;
  text: string;
  created_at: string;
  position: number;
}

/** Prompts queued for a session, in delivery order. */
export async function getAgentControlQueue(
  agentId: string,
  runtimeSessionId?: string | null,
  strict = false
): Promise<QueuedPrompt[]> {
  const query = runtimeSessionId
    ? `?runtime_session_id=${encodeURIComponent(runtimeSessionId)}`
    : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/queue${query}`
  );
  if (!response.ok && strict) throw new ControlRequestError(response.status);
  if (!response.ok) return [];
  const data = (await response.json().catch(() => ({}))) as {
    items?: QueuedPrompt[];
  };
  if (strict && !Array.isArray(data.items)) throw new Error('Missing queue');
  return Array.isArray(data.items) ? data.items : [];
}

/** Cancel a queued prompt that has not been delivered yet. */
export async function cancelAgentControlQueued(
  agentId: string,
  commandId: string,
  strict = false
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${encodeURIComponent(agentId)}/control/queue/${encodeURIComponent(commandId)}`,
    { method: 'DELETE' }
  );
  if (!response.ok && strict) throw new ControlRequestError(response.status);
  if (!response.ok && response.status !== 404) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Could not cancel the queued prompt')
    );
  }
}

/** Events replayed after a known `seq` (remote-control-api §6). */
export interface SessionProgressReplay {
  events: Record<string, unknown>[];
  latest_seq: number;
  reset?: boolean;
}

export async function getRuntimeSessionProgress(
  runtimeSessionId: string,
  afterSeq: number
): Promise<SessionProgressReplay> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${encodeURIComponent(runtimeSessionId)}/progress?after_seq=${afterSeq}`
  );
  if (!response.ok) throw new Error('Could not resume the live stream');
  return response.json();
}

/**
 * Send an operator note: a short instruction delivered to a running agent at
 * its next turn boundary. Same permission as the kill switch, and recorded as
 * a human decision.
 */
export async function sendOperatorNote(
  payload: OperatorNoteCreateRequest
): Promise<OperatorNote> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/operator-notes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to send the note'));
  }
  return response.json();
}

/** Recent notes for one agent, session or execution, newest first. */
export async function listOperatorNotes(params: {
  agentId?: string;
  runtimeSessionId?: string;
  executionId?: string;
  limit?: number;
}): Promise<OperatorNote[]> {
  return (await listOperatorNotesPage(params)).notes;
}

/** One page of notes, newest first, with the total across pages. */
export async function listOperatorNotesPage(params: {
  agentId?: string;
  runtimeSessionId?: string;
  executionId?: string;
  limit?: number;
  offset?: number;
}): Promise<{ notes: OperatorNote[]; total: number }> {
  const query = new URLSearchParams();
  if (params.agentId) query.set('agent_id', params.agentId);
  if (params.runtimeSessionId)
    query.set('runtime_session_id', params.runtimeSessionId);
  if (params.executionId) query.set('execution_id', params.executionId);
  if (params.limit) query.set('limit', String(params.limit));
  if (params.offset) query.set('offset', String(params.offset));
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/operator-notes?${query.toString()}`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to load notes'));
  }
  const payload: OperatorNoteList = await response.json();
  const notes = payload.notes || [];
  return { notes, total: payload.total ?? notes.length };
}

/** Live sessions per page of note targets: the server's upper bound. */
const NOTE_TARGETS_PAGE = 100;
/** Pages read before giving up: an agent with 500 live sessions is a bug. */
const NOTE_TARGETS_MAX_PAGES = 5;

/** Every live session a note can be aimed at, across pages. */
export async function listAllOperatorNoteSessionTargets(
  agentId: string
): Promise<OperatorNoteSessionTargets['sessions']> {
  const sessions: OperatorNoteSessionTargets['sessions'] = [];
  for (let page = 0; page < NOTE_TARGETS_MAX_PAGES; page += 1) {
    const result = await listOperatorNoteSessionTargets(
      agentId,
      sessions.length
    );
    const rows = result.sessions || [];
    sessions.push(...rows);
    if (!rows.length || sessions.length >= (result.total ?? 0)) break;
  }
  return sessions;
}

/**
 * The agent's live conversations a note can be aimed at, without the
 * enrollment placeholders the session list also carries.
 */
export async function listOperatorNoteSessionTargets(
  agentId: string,
  offset = 0
): Promise<OperatorNoteSessionTargets> {
  const query = new URLSearchParams({
    agent_id: agentId,
    limit: String(NOTE_TARGETS_PAGE),
    offset: String(offset),
  });
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/operator-notes/session-targets?${query.toString()}`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to load the live sessions')
    );
  }
  return response.json();
}

/** Withdraw a note that has not been delivered yet. */
export async function cancelOperatorNote(
  noteId: string
): Promise<OperatorNote> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/operator-notes/${encodeURIComponent(noteId)}/cancel`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to cancel the note')
    );
  }
  return response.json();
}

export async function sendAgentControlVoiceTranscript(
  agentId: string,
  payload: AgentControlVoiceTranscriptRequest,
  signal?: AbortSignal
): Promise<AgentControlCommandResponse> {
  const response = await ownerConsentRequest(
    fetchWithAuth,
    `${REST_API_PREFIX}/agents/${agentId}/control/voice-transcripts`,
    {
      signal,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );

  if (response.ok) {
    return response.json().catch(() => ({}));
  }

  const errorData = await response.json().catch(() => ({}));
  throw new ControlRequestError(
    response.status,
    extractErrorMessage(
      errorData,
      'Failed to send Agent Control voice transcript'
    ),
    errorData?.detail?.code
  );
}

export async function sendAgentControlTakeover(
  agentId: string,
  payload: {
    target_session_id?: string | null;
    client_request_id?: string;
    start_new_session?: boolean;
    spawn_worktree?: boolean;
  } = {},
  signal?: AbortSignal
): Promise<AgentControlCommandResponse> {
  const response = await ownerConsentRequest(
    fetchWithAuth,
    `${REST_API_PREFIX}/agents/${agentId}/control/takeover`,
    {
      signal,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (response.ok) {
    return response.json().catch(() => ({}));
  }
  const errorData = await response.json().catch(() => ({}));
  throw new ControlRequestError(
    response.status,
    extractErrorMessage(errorData, 'Failed to take over this session'),
    errorData?.detail?.code
  );
}

export async function sendAgentControlRelease(
  agentId: string,
  payload: {
    target_session_id?: string | null;
    client_request_id?: string;
  } = {},
  signal?: AbortSignal
): Promise<AgentControlCommandResponse> {
  const response = await ownerConsentRequest(
    fetchWithAuth,
    `${REST_API_PREFIX}/agents/${agentId}/control/release`,
    {
      signal,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (response.ok) {
    return response.json().catch(() => ({}));
  }
  const errorData = await response.json().catch(() => ({}));
  throw new ControlRequestError(
    response.status,
    extractErrorMessage(errorData, 'Failed to release this session')
  );
}

export async function getAccountGovernanceDefaults(): Promise<AccountGovernanceDefaultsResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/governance-defaults'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch account governance defaults');
  }
  return response.json();
}

export async function updateAccountGovernanceDefaults(
  defaults: AccountGovernanceDefaults
): Promise<AccountGovernanceDefaultsResponse> {
  const reader = getConsoleReaderIdentity();
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/governance-defaults',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(defaults),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to update account governance defaults');
  }
  const result: AccountGovernanceDefaultsResponse = await response.json();
  if (
    defaults.prefix_builtin_tools !== undefined &&
    result.defaults?.prefix_builtin_tools === defaults.prefix_builtin_tools &&
    reader &&
    reader === getConsoleReaderIdentity()
  ) {
    // A confirmed save can outlive the settings dialog. Discard older profile reads.
    invalidateUserProfileCache();
    setBuiltinPrefix(defaults.prefix_builtin_tools);
  }
  return result;
}

async function connectionNote(
  init?: RequestInit
): Promise<ConnectionNoteResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/connection-note',
    init
  );
  if (!response.ok) throw new Error('The connection note is unavailable');
  return response.json();
}

export function getConnectionNote(): Promise<ConnectionNoteResponse> {
  return connectionNote();
}

export function updateConnectionNote(
  note: string
): Promise<ConnectionNoteResponse> {
  return connectionNote({
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note }),
  });
}

export async function getAgentGovernance(
  agentId: string
): Promise<SubjectGovernanceResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}/governance`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch agent governance');
  }
  return response.json();
}

/** Ask the server to refuse the save when these settings changed since. */
function basedOn(revision?: string | null): string {
  return revision ? `?expected_revision=${encodeURIComponent(revision)}` : '';
}

export async function updateAgentGovernance(
  agentId: string,
  config: SubjectGovernanceConfig,
  revision?: string | null
): Promise<SubjectGovernanceResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/${agentId}/governance${basedOn(revision)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }
  );
  if (!response.ok) {
    if (response.status === 409) throw new GovernanceStaleError();
    throw new Error('Failed to update agent governance');
  }
  return response.json();
}

function flowGovernanceUrl(flowId: string): string {
  return `${REST_API_PREFIX}/account/governance/flows/${encodeURIComponent(flowId)}`;
}

export async function getFlowGovernance(
  flowId: string
): Promise<FlowGovernanceResponse> {
  const response = await fetchWithAuth(flowGovernanceUrl(flowId));
  if (!response.ok) {
    throw new Error('Failed to fetch flow governance');
  }
  return response.json();
}

export async function updateFlowGovernance(
  flowId: string,
  config: SubjectGovernanceConfig,
  revision?: string | null
): Promise<FlowGovernanceResponse> {
  const response = await fetchWithAuth(
    flowGovernanceUrl(flowId) + basedOn(revision),
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }
  );
  if (!response.ok) {
    if (response.status === 409) throw new GovernanceStaleError();
    throw new Error('Failed to update flow governance');
  }
  return response.json();
}

/** Drop the flow override so it inherits the account policy again. */
export async function resetFlowGovernance(
  flowId: string
): Promise<FlowGovernanceResponse> {
  const response = await fetchWithAuth(flowGovernanceUrl(flowId), {
    method: 'DELETE',
  });
  if (!response.ok) {
    throw new Error('Failed to reset flow governance');
  }
  return response.json();
}

export async function getAccountRuntimeSessionDetail(
  runtimeSessionId: string,
  _params: RuntimeSessionDetailParams = {}
): Promise<AccountRuntimeSessionDetailResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}`
  );
  if (!response.ok) {
    const refused = await historyUnavailableError(response);
    if (refused) throw refused;
    throw new Error('Failed to fetch session detail');
  }
  return response.json();
}

export async function getAccountRuntimeSessionInteractions(
  runtimeSessionId: string,
  params: RuntimeSessionInteractionsParams = {}
): Promise<AccountGatewayUsageSearchResponse> {
  const queryParams = new URLSearchParams();

  if (params.interactionQuery) {
    queryParams.set('interaction_query', params.interactionQuery);
  }
  if (typeof params.interactionLimit === 'number') {
    queryParams.set('interaction_limit', String(params.interactionLimit));
  }
  if (typeof params.interactionOffset === 'number') {
    queryParams.set('interaction_offset', String(params.interactionOffset));
  }

  const queryString = queryParams.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}/interactions${queryString ? `?${queryString}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch session interactions');
  }
  return response.json();
}

/**
 * Model turns merged into a session's activity timeline when it opens: the
 * latest ones. A busy session's full set was a megabyte (#1586).
 */
export const SESSION_ACTIVITY_TURNS = 20;

export async function getAccountRuntimeSessionActivityTimeline(
  runtimeSessionId: string,
  options: {
    limit?: number;
    operatorNoteId?: string | null;
    around?: string | null;
    before?: string | null;
    after?: string | null;
    /** Ask for what each call did, from the audit log. */
    arguments?: boolean;
  } = {}
): Promise<RuntimeSessionActivityListResponse> {
  const query = new URLSearchParams({
    limit: String(options.limit ?? SESSION_ACTIVITY_TURNS),
    page_by_turn: 'true',
  });
  if (options.arguments) query.set('arguments', 'true');
  if (options.around) query.set('around', options.around);
  if (options.before) query.set('before', options.before);
  if (options.after) query.set('after', options.after);
  // Older callers can still name a delivered note directly.
  if (options.operatorNoteId) {
    query.set('operator_note_id', options.operatorNoteId);
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}/activity?${query.toString()}`
  );
  if (!response.ok) {
    // This is the call that refuses when a session's whole activity sits
    // behind the plan's analytics window (`require_session_history`), so it
    // is where opening an old session learns that it is a plan fact rather
    // than a failure.
    const refused = await historyUnavailableError(response);
    if (refused) throw refused;
    throw new Error('Failed to fetch session activity timeline');
  }
  return response.json();
}

/**
 * Search the account's artifacts across sessions (`GET /api/v1/artifacts`,
 * #1086). `params` is passed through as is, so repeated keys (`kind`,
 * `label`) stay repeated.
 */
export async function searchAccountArtifacts(
  params: URLSearchParams
): Promise<ArtifactSearchResponse> {
  const query = params.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/artifacts${query ? `?${query}` : ''}`
  );
  if (response.status === 403) {
    throw await permissionErrorFromResponse(response);
  }
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to search artifacts')
    );
  }
  return response.json();
}

/** Most artifacts the session header reads (5 pages of the list maximum). */
export const SESSION_ARTIFACT_LIST_CAP = 1000;

/**
 * List a session's artifacts (descriptors only, never bytes), following
 * `next_cursor` up to {@link SESSION_ARTIFACT_LIST_CAP} items. The list route
 * has no total, so `truncated` says the header count is a lower bound.
 */
export async function listRuntimeSessionArtifacts(
  runtimeSessionId: string
): Promise<{ items: RuntimeSessionArtifactDescriptor[]; truncated: boolean }> {
  const items: RuntimeSessionArtifactDescriptor[] = [];
  let cursor: string | null | undefined = null;
  do {
    const query = new URLSearchParams({ limit: '200' });
    if (cursor) query.set('cursor', cursor);
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/runtime-sessions/${encodeURIComponent(
        runtimeSessionId
      )}/artifacts?${query.toString()}`
    );
    if (!response.ok) {
      throw new Error(`Failed to list session artifacts (${response.status})`);
    }
    const page = (await response.json()) as RuntimeSessionArtifactListResponse;
    const pageItems = Array.isArray(page?.items) ? page.items : [];
    items.push(...pageItems);
    // An empty page or a cursor that does not move ends the walk, so a
    // misbehaving server cannot keep the console fetching.
    const next =
      typeof page?.next_cursor === 'string' ? page.next_cursor : null;
    cursor = pageItems.length && next !== cursor ? next : null;
  } while (cursor && items.length < SESSION_ARTIFACT_LIST_CAP);
  return { items, truncated: Boolean(cursor) };
}

/**
 * Fetch the sessions most similar to this one.
 *
 * Reads vectors the indexing worker already wrote, so this costs the account
 * nothing and never fails for spend reasons. A comparison that could not run
 * comes back as an empty list with `degraded.reasons` naming why, so the
 * caller renders a sentence rather than an error.
 */
export async function getSimilarSessions(
  runtimeSessionId: string,
  params: SimilarSessionsParams = {}
): Promise<SimilarSessionsResponse> {
  const queryParams = new URLSearchParams();

  if (typeof params.limit === 'number') {
    queryParams.set('limit', String(params.limit));
  }
  if (typeof params.maxMatchesPerSession === 'number') {
    queryParams.set(
      'max_matches_per_session',
      String(params.maxMatchesPerSession)
    );
  }
  if (typeof params.windowDays === 'number') {
    queryParams.set('window_days', String(params.windowDays));
  }
  if (params.includeMatchText === false) {
    queryParams.set('include_match_text', 'false');
  }

  const queryString = queryParams.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}/similar${queryString ? `?${queryString}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch similar sessions');
  }
  return response.json();
}

export async function summarizeRuntimeSession(
  runtimeSessionId: string
): Promise<RuntimeSessionSummaryInsight> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}/summaries`,
    { method: 'POST' }
  );
  if (!response.ok) {
    throw new Error('Failed to summarize runtime session');
  }
  return response.json();
}

export interface AnalysisSelection {
  first: number;
  through: number | null;
  watermark: number;
  sources: string[];
  model_id: string | null;
}

export type AnalysisSuggestion =
  RuntimeSessionOptimizationResponse['suggestions'][number] & {
    turns?: { id: string; number: number }[];
    verifiable: boolean;
  };

export interface AnalysisScope {
  selection: AnalysisSelection;
  key: string;
  total: number;
  turns: number;
  requests: number;
  too_large: boolean;
  /** The furthest Through from First that fits the size limit. */
  fits_through?: number | null;
  can_generate: boolean;
  models: {
    id: string;
    name: string;
    provider: string;
    input_price: number | null;
    output_price: number | null;
  }[];
  active_job: string | null;
  result_id: string | null;
  previous: AnalysisSelection | null;
  result:
    | (Omit<RuntimeSessionOptimizationResponse, 'suggestions'> & {
        metered: boolean;
        suggestions: AnalysisSuggestion[];
      })
    | null;
}

export interface AnalysisReview {
  job_id: string;
  suggestion_id: string;
  tools: string[];
  operation: 'apply' | 'verify';
}
interface AnalysisChange {
  name: string;
  before: string | boolean | number;
  after: string | boolean | number;
}
export interface AnalysisPreview {
  revision: string;
  turn?: number;
  provider?: string;
  model?: string;
  trials?: number;
  cap?: number;
  estimate?: number;
  compacted?: boolean;
  changes?: AnalysisChange[];
  samples?: import('./components/what-this-allows').AccessSample[];
}

export interface AnalysisReceipt {
  verification?: RuntimeSessionReplayResponse;
  applied?: RuntimeSessionOptimizationAppliedAction;
  effective?: AnalysisChange[];
  audit_id?: string | null;
}

type AnalysisCalls = {
  scope: [Partial<AnalysisSelection>, AnalysisScope];
  generate: [
    { selection: AnalysisSelection; key: string; regenerate: boolean },
    RuntimeSessionOptimizationJobSubmitResponse,
  ];
  preview: [AnalysisReview, AnalysisPreview];
  confirm: [
    AnalysisReview & { revision: string; consented: boolean },
    AnalysisReceipt,
  ];
  history: [
    { offset: number },
    RuntimeSessionOptimizationActionListResponse & { total: number },
  ];
};

/** Scope and preview are read-only. Only explicit Generate or Confirm can spend. */
export async function sessionAnalysis<K extends keyof AnalysisCalls>(
  sessionId: string,
  action: K,
  input: AnalysisCalls[K][0],
  signal?: AbortSignal
): Promise<AnalysisCalls[K][1]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${encodeURIComponent(sessionId)}/optimizations/${action}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(input),
      signal,
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw Object.assign(
      new Error(
        typeof body?.detail === 'string'
          ? body.detail
          : 'Analysis unavailable. Try again.'
      ),
      { status: response.status }
    );
  }
  return response.json();
}

export async function optimizeRuntimeSession(
  runtimeSessionId: string,
  options: {
    regenerate?: boolean;
    modelId?: string | null;
    eventIds?: string[];
    sourceKinds?: string[];
    fromIndex?: number;
    toIndex?: number;
    cacheOnly?: boolean;
  } = {}
): Promise<RuntimeSessionOptimizationResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/optimizations`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        regenerate: Boolean(options.regenerate),
        model_id: options.modelId || null,
        event_ids: options.eventIds || [],
        source_kinds: options.sourceKinds || [],
        from_index: options.fromIndex ?? null,
        to_index: options.toIndex ?? null,
        cache_only: Boolean(options.cacheOnly),
      }),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to optimize runtime session');
  }
  return response.json();
}

/**
 * Submit the optimization analysis as an async background job.
 * POST /api/v1/billing/cost/runtime-sessions/{id}/optimizations/jobs
 *
 * The backend is idempotent: while a job for this session is still active,
 * re-submitting returns that job instead of queuing a second model pass.
 */
export async function submitRuntimeSessionOptimizationJob(
  runtimeSessionId: string,
  options: {
    regenerate?: boolean;
    modelId?: string | null;
    eventIds?: string[];
    sourceKinds?: string[];
    fromIndex?: number;
    toIndex?: number;
  } = {}
): Promise<RuntimeSessionOptimizationJobSubmitResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/optimizations/jobs`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        regenerate: Boolean(options.regenerate),
        model_id: options.modelId || null,
        event_ids: options.eventIds || [],
        source_kinds: options.sourceKinds || [],
        from_index: options.fromIndex ?? null,
        to_index: options.toIndex ?? null,
      }),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to submit optimization job');
  }
  return response.json();
}

/**
 * Poll one async optimization job's status, result, and error.
 * GET /api/v1/billing/cost/runtime-sessions/{id}/optimizations/jobs/{jobId}
 */
export async function getRuntimeSessionOptimizationJob(
  runtimeSessionId: string,
  jobId: string
): Promise<RuntimeSessionOptimizationJobStatusResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/optimizations/jobs/${jobId}`
  );
  if (!response.ok) {
    throw Object.assign(
      new Error(`Failed to load optimization job (${response.status})`),
      { status: response.status }
    );
  }
  return response.json();
}

/**
 * Fetch the bundled example session's optimization suggestions.
 *
 * Used to show a new account what the Optimize tab produces before its own
 * agents have generated traffic. The response is flagged `is_example` and must
 * always be labelled as sample data — it is never the user's own session, and
 * its figures must not be folded into any account total.
 */
export async function getExampleSessionOptimization(): Promise<RuntimeSessionOptimizationResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/runtime-sessions/example/optimization'
  );
  if (!response.ok) {
    throw new Error('Failed to load example session optimization');
  }
  return response.json();
}

export async function applyRuntimeSessionOptimization(
  runtimeSessionId: string,
  payload: {
    suggestionId: string;
    suggestionTitle?: string | null;
    action: RuntimeSessionOptimizationActionSpec;
  }
): Promise<RuntimeSessionOptimizationAppliedAction> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/optimizations/apply`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        suggestion_id: payload.suggestionId,
        suggestion_title: payload.suggestionTitle || null,
        action: payload.action,
      }),
    }
  );
  if (!response.ok) {
    let detail = 'Failed to apply optimization action';
    try {
      const body = await response.json();
      if (body && typeof body.detail === 'string') detail = body.detail;
    } catch {
      // Keep the generic message when the body is not JSON.
    }
    throw new Error(detail);
  }
  return response.json();
}

export async function listRuntimeSessionOptimizationActions(
  runtimeSessionId: string
): Promise<RuntimeSessionOptimizationActionListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/optimizations/actions`,
    { method: 'GET' }
  );
  if (!response.ok) {
    throw new Error('Failed to load applied optimization actions');
  }
  return response.json();
}

/**
 * Verify a candidate optimization's savings by re-executing the session's
 * stored request with and without the candidate applied. This re-sends the
 * stored request upstream and spends budget, so `consented` must be true.
 * POST /api/v1/billing/cost/runtime-sessions/{id}/replay
 */
export async function replayRuntimeSession(
  runtimeSessionId: string,
  payload: {
    candidate: {
      removedToolNames?: string[];
      filteredOutputFields?: Record<string, string[]>;
    };
    suggestionId?: string | null;
    consented: boolean;
    nRuns?: number;
  }
): Promise<RuntimeSessionReplayResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/runtime-sessions/${runtimeSessionId}/replay`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        candidate: {
          removed_tool_names: payload.candidate.removedToolNames || [],
          filtered_output_fields: payload.candidate.filteredOutputFields || {},
        },
        suggestion_id: payload.suggestionId || null,
        consented: payload.consented,
        n_runs: payload.nRuns ?? 3,
      }),
    }
  );
  if (!response.ok) {
    let detail = 'Failed to verify savings';
    try {
      const body = await response.json();
      if (body && typeof body.detail === 'string') detail = body.detail;
    } catch {
      // Keep the generic message when the body is not JSON.
    }
    throw new Error(detail);
  }
  return response.json();
}

/**
 * List the account's tool output filters. Each filter drops a set of fields
 * from a given tool's output (optionally scoped to a single managed agent) so
 * that bloated tool responses stop entering the model's context window.
 * GET /api/v1/billing/cost/output-filters → { items: ToolOutputFilter[] }
 */
export async function listToolOutputFilters(): Promise<ToolOutputFilter[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/output-filters'
  );
  if (!response.ok) {
    throw new Error('Failed to load tool output filters');
  }
  const data: ToolOutputFilterListResponse = await response.json();
  return Array.isArray(data?.items) ? data.items : [];
}

/**
 * Create a tool output filter that drops the given fields from a tool's output.
 * POST /api/v1/billing/cost/output-filters
 */
export async function createToolOutputFilter(
  payload: ToolOutputFilterCreateRequest
): Promise<ToolOutputFilter> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/cost/output-filters',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        server_name: payload.server_name ?? null,
        tool_name: payload.tool_name,
        dropped_fields: payload.dropped_fields,
        managed_agent_id: payload.managed_agent_id ?? null,
      }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to create tool output filter')
    );
  }
  return response.json();
}

/**
 * Delete a tool output filter by id.
 * DELETE /api/v1/billing/cost/output-filters/{id}
 */
export async function deleteToolOutputFilter(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/billing/cost/output-filters/${id}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    throw new Error('Failed to delete tool output filter');
  }
}

export async function updateAccountRuntimeSession(
  runtimeSessionId: string,
  payload: RuntimeSessionUpdateRequest
): Promise<RuntimeSessionSummary> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${runtimeSessionId}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to update session');
  }
  return response.json();
}

/** What ending this session would not stop. Read before asking. */
export async function getRuntimeSessionEndEffect(
  runtimeSessionId: string
): Promise<RuntimeSessionEndEffect> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${encodeURIComponent(runtimeSessionId)}/end-effect`
  );
  if (!response.ok) throw new Error('Could not check what keeps working');
  return response.json();
}

export async function getRuntimeSessionGatewayEvents(
  sessionId: string,
  options:
    | number
    | {
        tail?: number;
        limit?: number;
        offset?: number;
        /**
         * Keyset cursor: only events older than this event id. The page does
         * not shift when new events land at the head, as an offset does.
         */
        before?: string;
        around?: string | null;
        metadataOnly?: boolean;
        /**
         * `delta` leaves out history an older event on the same page already
         * carried; kept messages carry their original `position` (#1586).
         */
        history?: 'full' | 'delta';
        /**
         * With `history: 'delta'`, keep at most the last N messages per
         * event, so the oldest event on a page of a long session does not
         * carry the whole conversation (#1689).
         */
        historyWindow?: number;
        signal?: AbortSignal;
      } = {}
): Promise<FlowGatewayEventsResponse> {
  const searchParams = new URLSearchParams();
  if (typeof options === 'number') {
    searchParams.set('tail', String(options));
  } else {
    if (options.tail !== undefined)
      searchParams.set('tail', String(options.tail));
    if (options.limit !== undefined)
      searchParams.set('limit', String(options.limit));
    if (options.offset !== undefined)
      searchParams.set('offset', String(options.offset));
    if (options.before) searchParams.set('before', options.before);
    if (options.around) searchParams.set('around', options.around);
    if (options.metadataOnly) searchParams.set('metadata_only', 'true');
    if (options.history === 'delta') searchParams.set('history', 'delta');
    if (options.historyWindow !== undefined)
      searchParams.set('history_window', String(options.historyWindow));
  }
  const params = searchParams.toString() ? `?${searchParams.toString()}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${sessionId}/gateway-events${params}`,
    typeof options === 'number' ? {} : { signal: options.signal }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch runtime session gateway events');
  }
  return response.json();
}

export async function getRuntimeSessionRequests(
  sessionId: string,
  options: {
    limit?: number;
    offset?: number;
    failedOnly?: boolean;
    eventIds?: string[];
  } = {}
): Promise<RuntimeSessionRequestListResponse> {
  const searchParams = new URLSearchParams();
  if (options.limit !== undefined)
    searchParams.set('limit', String(options.limit));
  if (options.offset !== undefined)
    searchParams.set('offset', String(options.offset));
  if (options.failedOnly) searchParams.set('failed_only', 'true');
  if (options.eventIds) {
    for (const id of options.eventIds) searchParams.append('event_ids', id);
  }
  const params = searchParams.toString() ? `?${searchParams.toString()}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${sessionId}/requests${params}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch runtime session requests');
  }
  return response.json();
}

export async function getRuntimeSessionGatewayEventDetail(
  sessionId: string,
  eventId: string
): Promise<FlowGatewayEvent> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${sessionId}/gateway-events/${eventId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch runtime session gateway event detail');
  }
  return response.json();
}

export async function summarizeRuntimeSessionGatewayEvent(
  sessionId: string,
  eventId: string
): Promise<RuntimeSessionInteractionSummary> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${sessionId}/gateway-events/${eventId}/summary`,
    { method: 'POST' }
  );
  if (!response.ok) {
    throw new Error('Failed to summarize runtime session gateway event');
  }
  return response.json();
}

export async function getTrackers() {
  const response = await fetchWithAuth(REST_API_PREFIX + '/trackers');
  if (!response.ok) {
    throw new Error('Failed to fetch trackers');
  }
  return response.json();
}

/**
 * Pick a readable message from a tracker endpoint error body. FastAPI puts
 * it in `detail` (a string, or a list for validation errors).
 */
export function trackerErrorDetail(errorData: any, fallback: string): string {
  const detail = errorData?.detail ?? errorData?.message;
  if (typeof detail === 'string' && detail) {
    return detail;
  }
  return fallback;
}

/** Extra tracker settings sent with connection tests and project listing. */
export interface TrackerConnectionOptions {
  connectionDetails?: Record<string, unknown>;
  authType?: string;
}

export async function addTracker(trackerData: any) {
  const response = await fetchWithAuth(REST_API_PREFIX + '/trackers', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(trackerData),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(trackerErrorDetail(errorData, 'Failed to add tracker'));
  }
  return response.json();
}

export async function updateTracker(trackerId: string, trackerData: any) {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/trackers/${trackerId}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(trackerData),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(trackerErrorDetail(errorData, 'Failed to update tracker'));
  }
  return response.json();
}

export async function deleteTracker(trackerId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/trackers/${trackerId}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to delete tracker');
  }
}

export async function validateTrackerToken(
  type: string,
  token: string,
  url?: string,
  username?: string,
  id?: string,
  options: TrackerConnectionOptions = {}
) {
  const payload: {
    tracker_id?: string;
    tracker_type: string;
    api_key: string;
    url?: string;
    connection_details?: Record<string, unknown>;
    auth_type?: string;
  } = {
    tracker_type: type,
    api_key: token,
  };
  if (id) {
    payload.tracker_id = id;
  }
  if (url) {
    payload.url = url;
  }
  if (type.toLowerCase() === 'jira' && username) {
    payload.connection_details = { username };
  }
  if (options.connectionDetails) {
    payload.connection_details = {
      ...(payload.connection_details ?? {}),
      ...options.connectionDetails,
    };
  }
  if (options.authType) {
    payload.auth_type = options.authType;
  }

  const response = await fetchWithAuth(
    REST_API_PREFIX + '/trackers/test-and-list-orgs',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );

  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    // FastAPI HTTPException bodies carry `detail`; keep `message` for
    // older/non-standard error shapes.
    throw new Error(
      errorData.detail ?? errorData.message ?? 'Failed to validate token'
    );
  }
  return response.json();
}

export async function listProjectsForOrg(
  trackerType: string,
  token: string,
  orgId: string,
  url?: string,
  username?: string,
  trackerId?: string,
  options: TrackerConnectionOptions = {}
) {
  const payload: any = {
    tracker_id: trackerId,
    tracker_type: trackerType,
    api_key: token,
    organization_identifier: orgId,
  };
  if (url) {
    payload.url = url;
  }
  if (trackerType.toLowerCase() === 'jira' && username) {
    payload.connection_details = { username };
  }
  if (options.connectionDetails) {
    payload.connection_details = {
      ...(payload.connection_details ?? {}),
      ...options.connectionDetails,
    };
  }
  if (options.authType) {
    payload.auth_type = options.authType;
  }

  const response = await fetchWithAuth(
    REST_API_PREFIX + '/trackers/list-projects-for-org',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );

  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      errorData.detail ??
        errorData.message ??
        'Failed to list projects for organization'
    );
  }
  return response.json();
}

export async function getDuplicateIssues(
  status: 'opened' | 'closed' | 'all' = 'opened'
): Promise<DuplicatePair[]> {
  // Exact path, no trailing slash: "/issue-duplicates/" answers with a
  // redirect that a TLS-terminating proxy turns into a blocked http:// URL.
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issue-duplicates?status=${status}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch duplicate issues');
  }
  const data = await response.json();
  return Array.isArray(data?.duplicates) ? data.duplicates : [];
}

export async function getIssueCount(): Promise<{ total_issues: number }> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/issues-count');
  if (!response.ok) {
    throw new Error('Failed to fetch issue count');
  }
  return response.json();
}

export async function listIssues(params: {
  project_id?: string;
  tracker_id?: string;
  status?: 'open' | 'closed' | 'all';
  q?: string;
  skip?: number;
  limit?: number;
  sort?: 'updated_desc';
}): Promise<IssueListResponse> {
  const query = new URLSearchParams();
  if (params.project_id) query.set('project_id', params.project_id);
  if (params.tracker_id) query.set('tracker_id', params.tracker_id);
  if (params.status) query.set('status', params.status);
  if (params.q) query.set('q', params.q);
  if (params.skip !== undefined) query.set('skip', String(params.skip));
  if (params.limit !== undefined) query.set('limit', String(params.limit));
  if (params.sort) query.set('sort', params.sort);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issues?${query.toString()}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch issues');
  }
  return response.json();
}

export async function listProjectPullRequests(
  projectId: string,
  params?: {
    state?: 'open';
    limit?: number;
    page?: number;
    refresh?: boolean;
  }
): Promise<PullRequestListResponse> {
  const query = new URLSearchParams();
  query.set('state', params?.state || 'open');
  if (params?.limit !== undefined) query.set('limit', String(params.limit));
  if (params?.page !== undefined) query.set('page', String(params.page));
  if (params?.refresh) query.set('refresh', '1');
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/projects/${encodeURIComponent(projectId)}/pull-requests?${query.toString()}`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    // Older servers included connection settings in this error's detail.
    const configurationError =
      typeof errorData?.detail === 'string' &&
      /^Configuration error for tracker:/i.test(errorData.detail);
    const repairable =
      [400, 403].includes(response.status) && !configurationError;
    throw new ApiError(
      repairable
        ? trackerErrorDetail(errorData, 'Failed to fetch pull requests')
        : 'Failed to fetch pull requests',
      response.status,
      configurationError
        ? 'tracker_configuration_error'
        : repairable
          ? 'tracker_repair_required'
          : undefined
    );
  }
  return response.json();
}

export async function getIssue(issueId: string): Promise<IssueListItem> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issues/${encodeURIComponent(issueId)}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch issue');
  }
  return response.json();
}

export async function getIssueDuplicateAiStatus(): Promise<{
  configured: boolean;
  model_name: string | null;
}> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue-duplicates/ai-status'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch AI status');
  }
  return response.json();
}

export async function searchIssues(
  params: FetchIssuesListParams
): Promise<any[]> {
  const queryParams = new URLSearchParams();

  // Use similarity search when there's a query, fulltext otherwise
  if (params.query && params.query.trim()) {
    queryParams.append('search_type', 'similarity');
    queryParams.append('embedding_type', 'issue');
    queryParams.append('query', params.query);
  } else {
    // Use fulltext search with empty query to list all issues
    queryParams.append('search_type', 'fulltext');
    queryParams.append('query', '');
    queryParams.append('sort', 'newest');
  }

  if (params.limit) {
    queryParams.append('limit', params.limit.toString());
  }

  if (params.skip) {
    queryParams.append('skip', params.skip.toString());
  }

  if (params.project_ids && params.project_ids.length > 0) {
    params.project_ids.forEach((id) => queryParams.append('project_id', id));
  }

  if (params.status) {
    queryParams.append('status', params.status);
  }

  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/search?${queryParams.toString()}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch issues list');
  }
  const data = await response.json();
  return data.results.map((r: any) => r.item);
}

/**
 * An HTTP refusal, carrying the server's own case name.
 *
 * Some refusals need more than a sentence: a login blocked by
 * `email_not_verified` has to grow a "resend the email" action, and only the
 * code tells the caller which refusal it is. The message is unchanged, so
 * existing `error.message` handling keeps working.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  /** The refusal body as sent, for the few callers that need a field. */
  readonly detail?: Record<string, unknown>;
  /** False when no Preloop answer came back, such as a proxy's error page. */
  readonly answered: boolean;

  constructor(
    message: string,
    status: number,
    code?: string,
    detail?: Record<string, unknown>,
    answered = true
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.answered = answered;
  }
}

export async function post(url: string, body: any) {
  const response = await window.fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    credentials: 'include',
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    // Try to extract error detail from response body
    let errorMessage = `HTTP error! status: ${response.status}`;
    let code: string | undefined;
    let detail: Record<string, unknown> | undefined;
    let answered = false;
    try {
      const errorData = await response.json();
      if (errorData.detail) {
        answered = true;
        errorMessage = extractErrorMessage(errorData, errorMessage);
        if (errorData.detail && typeof errorData.detail === 'object') {
          detail = errorData.detail as Record<string, unknown>;
          if (typeof detail.code === 'string') {
            code = detail.code;
          }
        }
      }
    } catch (e) {
      // If JSON parsing fails, use the default error message
    }
    throw new ApiError(errorMessage, response.status, code, detail, answered);
  }
  return response.json();
}

/**
 * Ask for another verification email.
 *
 * Deliberately anonymous and deliberately vague: the endpoint answers the
 * same way whether or not the address exists, so this cannot be used to
 * discover who has an account. It is rate limited server-side, and a 429
 * comes back as its own sentence.
 */
export async function resendVerificationEmail(email: string): Promise<string> {
  const data = await post(REST_API_PREFIX + '/auth/resend-verification', {
    email,
  });
  return typeof data?.message === 'string'
    ? data.message
    : 'If that address needs verifying, a new link is on its way.';
}

export async function detectIssueDependencies(
  issueIds: string[]
): Promise<DependencyResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue-dependencies/detect',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ issue_ids: issueIds }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to detect issue dependencies')
    );
  }
  return response.json();
}

export async function extendIssueDependencyScan(
  issueIds: string[],
  extendBy: number
): Promise<DependencyResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue-dependencies/extend',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ issue_ids: issueIds, extend_by: extendBy }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to extend issue dependency scan')
    );
  }
  return response.json();
}

export async function commitIssueDependencies(
  dependencies: DependencyPair[]
): Promise<DependencyResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue-dependencies/commit',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dependencies }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to commit issue dependencies')
    );
  }
  return response.json();
}

export interface UserProfile {
  display_name?: string | null;
  prefix_builtin_tools?: boolean;
  enroll_only?: boolean;
  is_account_owner?: boolean;
  /** The caller's user id. Matches an approval route's approver_user_ids. */
  id: string;
  /** Canonical person; id remains the account membership identifier. */
  person_id?: string | null;
  account_id: string;
  username: string;
  email: string;
  full_name?: string | null;
  email_verified: boolean;
  is_superuser?: boolean;
  /** null/undefined = RBAC inactive (OSS); array = allow-list */
  permissions?: string[] | null;
  avatar_url?: string | null;
  avatar_source?: string | null;
  /**
   * Whether this person has already chosen a plan.
   *
   * Absent or true means "never ask", which is what an older server and
   * every settled account both produce, at no cost: no request is made at
   * all. Only an explicit false sends the console on to the billing plugin
   * for the authoritative answer, and that costs at most one request per
   * page load, only while the account is still being asked. The plugin's
   * durable refusals are remembered by {@link getPlanChoice} for the tab, so
   * the cohorts it turns away without writing anything down do not re-ask on
   * every route change either.
   */
  plan_choice_made?: boolean;
  /**
   * Teams the caller belongs to in account_id. Intersect with an approval
   * workflow's approver_team_ids to tell whether an approval waits on them.
   */
  team_ids: string[];
}

/** Only an explicit null permission list means unrestricted access. */
export function hasConsoleIdentity(
  user: UserProfile | null
): user is UserProfile {
  return (
    typeof user?.id === 'string' &&
    !!user.id.trim() &&
    typeof user.account_id === 'string' &&
    !!user.account_id.trim() &&
    (user.permissions === null || Array.isArray(user.permissions))
  );
}

export interface AvatarResponse {
  avatar_url: string | null;
  avatar_source: string | null;
}

export async function uploadAvatar(file: File): Promise<AvatarResponse> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await fetchWithAuth(REST_API_PREFIX + '/users/me/avatar', {
    method: 'PUT',
    body: formData,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    if (typeof detail.detail === 'string') {
      throw new Error(detail.detail);
    }
    if (response.status === 413) {
      throw new Error('Image too large to upload.');
    }
    throw new Error(`Failed to upload avatar (${response.status})`);
  }
  // Discard profile reads started before the canonical avatar changed.
  invalidateUserProfileCache();
  return response.json();
}

export async function deleteAvatar(): Promise<AvatarResponse> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/users/me/avatar', {
    method: 'DELETE',
  });
  if (!response.ok) {
    throw new Error('Failed to delete avatar');
  }
  invalidateUserProfileCache();
  return response.json();
}

// Account
export async function getUserProfile(): Promise<UserProfile> {
  // A second tab may have switched memberships before its storage event.
  const identity = getConsoleReaderIdentity();
  if (identity !== userProfileIdentity) {
    if (userProfileCache || userProfileInflight) invalidateUserProfileCache();
    userProfileIdentity = identity;
  }
  const now = Date.now();
  if (userProfileCache && userProfileCache.expiresAt > now) {
    return userProfileCache.data;
  }
  if (userProfileInflight) {
    return userProfileInflight;
  }

  const epoch = userProfileEpoch;
  const readers = [...profileReaders];
  userProfileInflight = (async () => {
    try {
      const response = await fetchWithAuth(REST_API_PREFIX + '/auth/users/me', {
        outlivesPage: true,
      });
      if (!response.ok) {
        throw new ApiError('Failed to fetch user profile', response.status);
      }
      const data = (await response.json()) as UserProfile;
      if (
        epoch === userProfileEpoch &&
        identity === getConsoleReaderIdentity()
      ) {
        setBuiltinPrefix(data.prefix_builtin_tools === true);
        userProfileCache = {
          data,
          expiresAt: Date.now() + USER_PROFILE_CACHE_TTL_MS,
        };
        for (const reader of readers) {
          if (profileReaders.has(reader)) reader(data);
        }
      }
      return data;
    } finally {
      if (epoch === userProfileEpoch) {
        userProfileInflight = null;
      }
    }
  })();

  return userProfileInflight;
}

// The header resolves before the opening page connects. Hand that page the
// successful response once. A failed passive read must never suppress an
// ordinary request or its sign-in challenge.
export function shareBootAccount(
  profile: UserProfile,
  details: Promise<AccountOrganization | null>
): void {
  if (userProfileCache?.data === profile) {
    userProfileCache.bootAccount = { pathname: location.pathname, details };
  }
}

let bootAccountRevision = 0;

export function clearBootAccount(): void {
  bootAccountRevision++;
  if (userProfileCache) delete userProfileCache.bootAccount;
}

if (typeof window !== 'undefined') {
  window.addEventListener(LOCATION_CHANGED, () => {
    // A page that already took the pending answer keeps it.
    const boot = userProfileCache?.bootAccount;
    if (boot && boot.pathname !== location.pathname) clearBootAccount();
  });
}

async function takeBootAccount(): Promise<AccountOrganization | undefined> {
  const entry = userProfileCache;
  if (!entry?.bootAccount) return;
  const { pathname, details } = entry.bootAccount;
  delete entry.bootAccount;
  const revision = bootAccountRevision;
  if (pathname !== location.pathname) return;
  const result = await details;
  if (
    revision === bootAccountRevision &&
    entry === userProfileCache &&
    result?.id === entry.data.account_id &&
    pathname === location.pathname &&
    entry.expiresAt > Date.now() &&
    localStorage.getItem('accessToken') &&
    userProfileIdentity &&
    userProfileIdentity === getConsoleReaderIdentity()
  )
    return result;
}

export async function getAccountDetails(options?: { passive: boolean }) {
  const first = !options?.passive && (await takeBootAccount());
  if (first) return first;
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/details',
    options
  );
  if (!response.ok) {
    throw new Error('Failed to fetch account details');
  }
  return response.json();
}

export async function updateUserProfile(details: {
  full_name?: string;
  username?: string;
  email?: string;
}): Promise<UserProfile> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/users/me', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(details),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(detail, 'Failed to update user profile')
    );
  }
  const data = await response.json();
  // Profile changed — drop cached /me so the next reader gets fresh data.
  invalidateUserProfileCache();
  return data;
}

export async function changePassword(passwords: {
  current_password: string;
  new_password: string;
}) {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/users/me/password',
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(passwords),
    }
  );
  if (response.status === 204) {
    return;
  }
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to change password')
    );
  }
}

/** One CLI login (`preloop auth login`) of the signed-in user. */
export interface CliSession {
  id: string;
  created_at: string;
  last_seen_at: string | null;
  user_agent: string | null;
  hostname: string | null;
  /** True for the session the request's own token belongs to. */
  current: boolean;
}

/** List the signed-in user's active CLI logins. */
export async function listCliSessions(): Promise<CliSession[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/sessions/cli');
  if (!response.ok) {
    throw new ApiError('Failed to load CLI sessions', response.status);
  }
  return response.json();
}

/** Revoke one CLI login; its access and refresh tokens stop working. */
export async function revokeCliSession(sessionId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/sessions/cli/${encodeURIComponent(sessionId)}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to revoke CLI session')
    );
  }
}

// API Keys
export async function getApiKeys(): Promise<ApiKey[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/api-keys');
  if (!response.ok) {
    throw new Error('Failed to fetch API keys');
  }
  return response.json();
}

/** The person's deleted keys that something still tries. */
export async function getDeletedKeysInUse(): Promise<DeletedKeyInUse[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/api-keys/deleted-in-use'
  );
  if (!response.ok) throw new Error('Failed to fetch deleted keys');
  const keys: unknown = await response.json();
  return Array.isArray(keys) ? keys : [];
}

/** One server page of API keys, with the counts the list footer needs. */
export interface ApiKeyPage {
  items: ApiKey[];
  /** Keys matching the search and retired filter, across every page. */
  total: number;
  /** Revoked or expired keys matching the search, or null if not sent. */
  retired: number | null;
}

/**
 * One page of the user's API keys (#1694). `sort` is `name`, `created` or
 * `expires`, with a leading `-` for descending.
 */
export async function getApiKeysPage(params: {
  limit: number;
  offset: number;
  search?: string;
  includeRetired: boolean;
  sort?: string;
}): Promise<ApiKeyPage> {
  const query = new URLSearchParams({
    limit: String(params.limit),
    offset: String(params.offset),
    include_retired: String(params.includeRetired),
    sort: params.sort || '-created',
  });
  if (params.search) query.set('q', params.search);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys?${query}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch API keys');
  }
  const items: ApiKey[] = await response.json();
  const header = (name: string): number | null => {
    const raw = response.headers.get(name);
    const value = raw === null ? NaN : Number(raw);
    return Number.isFinite(value) ? value : null;
  };
  return {
    items,
    total: header('X-Total-Count') ?? items.length,
    retired: header('X-Retired-Count'),
  };
}

/**
 * How many of the user's API keys are usable (active, not expired). The
 * Overview reads this instead of the whole key list (#1694).
 */
export async function getApiKeyCount(): Promise<{ active: number }> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/api-keys/count'
  );
  if (!response.ok) {
    throw new Error('Failed to count API keys');
  }
  return response.json();
}

export async function createApiKey(
  name: string,
  expires_at: string | null,
  purpose?: 'mcp_client'
): Promise<ApiKey> {
  const body = {
    name,
    expires_at,
    purpose,
    scopes: purpose === 'mcp_client' ? ['mcp:read', 'mcp:write'] : undefined,
  };
  const response = await fetchWithAuth(REST_API_PREFIX + '/auth/api-keys', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to create API key'));
  }
  return response.json();
}

export async function deleteApiKey(keyId: string) {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys/${keyId}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === 'string' ? body.detail : 'Failed to delete API key'
    );
  }
}

export async function getApiKey(
  keyId: string,
  signal?: AbortSignal
): Promise<ApiKey> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys/${keyId}`,
    { cache: 'no-store', signal, passive: !!signal }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch API key');
  }
  return response.json();
}

export async function getApiKeyActivity(keyId: string): Promise<any[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys/${keyId}/activity`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch API key activity');
  }
  return response.json();
}

export async function getApiKeyGovernance(
  keyId: string
): Promise<SubjectGovernanceResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys/${keyId}/governance`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch API key governance');
  }
  return response.json();
}

export async function updateApiKeyGovernance(
  keyId: string,
  config: SubjectGovernanceConfig
): Promise<SubjectGovernanceResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/api-keys/${keyId}/governance`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to update API key governance');
  }
  return response.json();
}

export async function getApiKeyGatewayUsageSummary(
  keyId: string,
  params: GatewayUsageSummaryParams = {}
): Promise<ApiKeyGatewayUsageSummaryResponse> {
  const query = new URLSearchParams();
  if (params.startDate) query.append('start_date', params.startDate);
  if (params.endDate) query.append('end_date', params.endDate);

  const queryString = query.toString();
  const url = `${REST_API_PREFIX}/auth/api-keys/${keyId}/gateway-usage/summary${queryString ? `?${queryString}` : ''}`;

  const response = await fetchWithAuth(url);
  if (!response.ok) {
    throw new Error('Failed to fetch API key gateway usage summary');
  }
  return response.json();
}

// AI Models
export async function getAIModels(
  options: {
    /** Only the default models: for "is there a default?" checks (#1695). */
    defaultOnly?: boolean;
    includeExecutorEligibility?: boolean;
  } = {}
): Promise<AIModel[]> {
  const query = new URLSearchParams();
  if (options.defaultOnly) query.set('default_only', 'true');
  if (options.includeExecutorEligibility === false)
    query.set('include_executor_eligibility', 'false');
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models${query.size ? '?' + query.toString() : ''}`
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch AI models', response.status);
  }
  return response.json();
}

export async function getAIModel(modelId: string): Promise<AIModel> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch AI model');
  }
  return response.json();
}

export async function createAIModel(model: any, connectionId?: string) {
  const response = await fetchWithAuth(
    REST_API_PREFIX +
      '/ai-models' +
      (connectionId
        ? '?connection_id=' + encodeURIComponent(connectionId)
        : ''),
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(model),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to create AI model')
    );
  }
  return response.json();
}

export async function updateAIModel(
  modelId: string,
  model: any,
  modelOnly = false
) {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}${modelOnly ? '?model_only=true' : ''}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(model),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    // 409 tells a caller that its precondition did not hold.
    throw Object.assign(
      new Error(extractErrorMessage(errorData, 'Failed to update AI model')),
      { status: response.status }
    );
  }
  return response.json();
}

export async function transcribeAudio(
  audio: Blob,
  options: { aiModelId?: string | null; filename?: string } = {}
): Promise<SpeechToTextResponse> {
  const formData = new FormData();
  formData.append('audio', audio, options.filename || 'audio.webm');
  if (options.aiModelId) {
    formData.append('ai_model_id', options.aiModelId);
  }
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/audio/transcriptions',
    {
      method: 'POST',
      body: formData,
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    // The status tells the person what to do (no model, no access, too long).
    throw Object.assign(
      new Error(extractErrorMessage(errorData, 'Failed to transcribe audio')),
      { status: response.status }
    );
  }
  return response.json();
}

export async function synthesizeSpeech(
  request: TextToSpeechRequest
): Promise<Blob> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/audio/speech', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to synthesize speech')
    );
  }
  return response.blob();
}

/** A delete refused because flows still select the model (409 model_in_use). */
export class ModelInUseError extends Error {
  /** Every enabled flow of the account that selects the model. */
  readonly flowCount: number;
  /** Disabled flows that will lose the model but do not block. */
  readonly disabledFlowCount: number;
  /** The enabled flows this caller can see; may be fewer than flowCount. */
  readonly flows: AIModelFlowLink[];

  constructor(
    message: string,
    flowCount: number,
    flows: AIModelFlowLink[],
    disabledFlowCount = 0
  ) {
    super(message);
    this.name = 'ModelInUseError';
    this.flowCount = flowCount;
    this.disabledFlowCount = disabledFlowCount;
    this.flows = flows;
  }
}

/**
 * Delete a model. Without ``force`` the server refuses with 409 while flows
 * select the model, thrown here as ``ModelInUseError`` naming them; with it
 * those flows are left without a model.
 */
export async function deleteAIModel(
  modelId: string,
  options: { force?: boolean } = {}
) {
  const query = options.force ? '?force=true' : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}${query}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    const detail = errorData?.detail;
    if (response.status === 409 && detail?.code === 'model_in_use') {
      throw new ModelInUseError(
        extractErrorMessage(errorData, 'Flows still use this model'),
        Number(detail.flow_count) || 0,
        Array.isArray(detail.flows) ? detail.flows : [],
        Number(detail.disabled_flow_count) || 0
      );
    }
    throw new Error(
      extractErrorMessage(errorData, 'Failed to delete AI model')
    );
  }
}

/**
 * How a provider model list was obtained. "live" means the provider's own
 * catalog answered; "fallback" means a static known-models list stood in and
 * `error` carries a short safe reason code (never raw provider text).
 */
/**
 * Short, safe reasons the server reports for a fallback model list.
 *
 * This vocabulary mirrors the server's fixed set (see
 * `preloop.services.ai_model_provider`). Raw exception text is deliberately
 * never sent, because it can embed endpoint URLs or key material. An
 * authentication failure that the provider rejected as a bad key still
 * raises a 401 instead of returning a fallback list; `auth` is reserved
 * for provenance-only auth failures.
 */
export type AvailableModelsFallbackReason =
  | 'timeout'
  | 'network'
  | 'empty_response'
  | 'unsupported'
  | 'missing_endpoint'
  | 'sdk_missing'
  | 'missing_key'
  | 'auth'
  | 'subscription_oauth'
  | 'unknown';

export interface AvailableModelsResult {
  models: string[];
  source: 'live' | 'fallback';
  error?: AvailableModelsFallbackReason;
  warnings?: string[];
}

/**
 * AWS credential fields for the bedrock provider's model listing.
 * Carried in the POST body for the same reason as `apiKey`.
 */
export interface AwsDiscoveryAuth {
  bearerToken?: string;
  accessKeyId?: string;
  secretAccessKey?: string;
  sessionToken?: string;
  region?: string;
}

/**
 * List the models a provider offers, for the model picker.
 *
 * The API key goes in the POST body, never the query string: as a query
 * parameter it was written to server access logs in plaintext.
 *
 * `apiEndpoint` is required for the openai-compatible and custom providers,
 * which have no fixed catalog and are listed from the endpoint's own
 * OpenAI-compatible GET /models.
 *
 * `aiModelId` is the existing model row when editing. The server decrypts
 * the stored key and lists live; the stored key is never returned. A typed
 * `apiKey` still wins.
 *
 * `awsAuth` carries explicit AWS credentials for the bedrock provider.
 *
 * Tolerates the old bare string[] response (pre-provenance servers) by
 * mapping it to { models, source: 'live' }.
 */
export async function getAvailableModelsForProvider(
  provider: string,
  apiKey?: string,
  modelKind: 'llm' | 'stt' | 'tts' = 'llm',
  apiEndpoint?: string,
  awsAuth?: AwsDiscoveryAuth,
  aiModelId?: string,
  signal?: AbortSignal
): Promise<AvailableModelsResult> {
  const url = `${REST_API_PREFIX}/ai-models/providers/${provider}/available-models`;
  const response = await fetchWithAuth(url, {
    method: 'POST',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      model_kind: modelKind,
      ...(apiKey ? { api_key: apiKey } : {}),
      ...(apiEndpoint ? { api_endpoint: apiEndpoint } : {}),
      ...(aiModelId ? { ai_model_id: aiModelId } : {}),
      ...(awsAuth?.bearerToken
        ? { aws_bearer_token_bedrock: awsAuth.bearerToken }
        : {}),
      ...(awsAuth?.accessKeyId
        ? { aws_access_key_id: awsAuth.accessKeyId }
        : {}),
      ...(awsAuth?.secretAccessKey
        ? { aws_secret_access_key: awsAuth.secretAccessKey }
        : {}),
      ...(awsAuth?.sessionToken
        ? { aws_session_token: awsAuth.sessionToken }
        : {}),
      ...(awsAuth?.region ? { aws_region_name: awsAuth.region } : {}),
    }),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to fetch available models')
    );
  }
  const data = await response.json();
  if (Array.isArray(data)) {
    return { models: data as string[], source: 'live' };
  }
  return {
    models: Array.isArray(data?.models) ? (data.models as string[]) : [],
    source: data?.source === 'fallback' ? 'fallback' : 'live',
    ...(data?.error ? { error: data.error } : {}),
    ...(Array.isArray(data?.warnings)
      ? {
          warnings: data.warnings.filter(
            (warning: unknown) => typeof warning === 'string'
          ),
        }
      : {}),
  };
}

/**
 * Fetch one row per configured model: usage, active sessions, price source.
 *
 * One request for the whole page. Asking per model instead is what emptied
 * the API connection pool on 2026-09-03; the per-model endpoints are for the
 * detail page, where a person is looking at exactly one model.
 */
export async function getAIModelsOverview(
  params: GatewayUsageSummaryParams & {
    /** Also return the prior window's spend, in the same request (#1694). */
    includePriorPeriod?: boolean;
  } = {},
  signal?: AbortSignal
): Promise<AIModelsOverviewResponse> {
  const { includePriorPeriod, ...usageParams } = params;
  let query = buildGatewayUsageQuery(usageParams);
  if (includePriorPeriod) {
    query += `${query ? '&' : '?'}include_prior_period=true`;
  }
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/overview${query}`,
    signal ? { signal, passive: true } : undefined
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch AI models overview', response.status);
  }
  return response.json();
}

export async function getAIModelsFailureCounts(
  params: GatewayUsageSummaryParams,
  onFallback?: (overview: AIModelsOverviewResponse) => void,
  signal?: AbortSignal
): Promise<Record<string, number>> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/overview/failure-counts${buildGatewayUsageQuery(params)}`,
    signal ? { signal, passive: true } : undefined
  );
  if (response.status === 404) {
    signal?.throwIfAborted();
    const overview = await getAIModelsOverview(params, signal);
    onFallback?.(overview);
    return Object.fromEntries(
      overview.models.flatMap(({ ai_model_id, failed_requests_since }) =>
        typeof failed_requests_since === 'number'
          ? [[ai_model_id, failed_requests_since]]
          : []
      )
    );
  }
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch AI model failure counts',
      response.status
    );
  }
  return response.json();
}

export async function getAIModelsUsageOverview(
  params: Pick<GatewayUsageSummaryParams, 'startDate' | 'endDate'> = {}
): Promise<AIModelsUsageOverviewResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/overview/usage${buildGatewayUsageQuery(params)}`
  );
  if (response.status === 404) {
    // Older API replicas can still supply all the fields Inventory reads.
    return getAIModelsOverview(params);
  }
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch AI models usage overview',
      response.status
    );
  }
  return response.json();
}

export async function getAIModelGatewayUsageSummary(
  modelId: string,
  params: GatewayUsageSummaryParams = {}
): Promise<AIModelGatewayUsageSummaryResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}/summary${buildGatewayUsageQuery(params)}`
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch AI model usage summary',
      response.status
    );
  }
  return response.json();
}

export async function getAIModelRuntimeSessions(
  modelId: string,
  params: RuntimeSessionListParams = {}
): Promise<AIModelRuntimeSessionListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}/runtime-sessions${buildRuntimeSessionListQuery(params)}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch AI model runtime sessions');
  }
  return response.json();
}

/** Owner opt-in for running own flows on a subscription model. */
export interface AIModelOwnerFlowUse {
  applicable: boolean;
  enabled: boolean;
  can_manage: boolean;
  usage: {
    request_count: number;
    total_tokens: number;
    execution_count: number;
    api_equivalent_cost: number;
  } | null;
}

export async function getAIModelOwnerFlowUse(
  modelId: string
): Promise<AIModelOwnerFlowUse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${encodeURIComponent(modelId)}/owner-flow-use`
  );
  if (!response.ok) {
    throw new Error('Could not load the flow setting for this subscription');
  }
  return (await response.json()) as AIModelOwnerFlowUse;
}

export async function setAIModelOwnerFlowUse(
  modelId: string,
  enabled: boolean
): Promise<AIModelOwnerFlowUse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${encodeURIComponent(modelId)}/owner-flow-use`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    }
  );
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as {
      detail?: unknown;
    };
    throw new Error(
      typeof body.detail === 'string'
        ? body.detail
        : 'Could not change the flow setting'
    );
  }
  return (await response.json()) as AIModelOwnerFlowUse;
}

/** Agents and flows configured to use the model (configuration only). */
export async function getAIModelUsedBy(
  modelId: string,
  signal?: AbortSignal
): Promise<AIModelUsedByResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${encodeURIComponent(modelId)}/used-by`,
    { signal }
  );
  if (!response.ok) {
    throw new Error('Could not load what uses this model');
  }
  const body = (await response.json()) as Partial<AIModelUsedByResponse>;
  return {
    agents: Array.isArray(body.agents) ? body.agents : [],
    flows: Array.isArray(body.flows) ? body.flows : [],
    ci_identities: Array.isArray(body.ci_identities) ? body.ci_identities : [],
    shared_credential_models: Array.isArray(body.shared_credential_models)
      ? body.shared_credential_models
      : [],
    enabled_flow_count: Number(body.enabled_flow_count) || 0,
    disabled_flow_count: Number(body.disabled_flow_count) || 0,
    truncated: body.truncated === true,
  };
}

export async function getAIModelGatewayUsageSearch(
  modelId: string,
  params: GatewayUsageSearchParams = {}
): Promise<AIModelGatewayUsageSearchResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/ai-models/${modelId}/interactions${buildGatewayUsageQuery(params)}`
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch AI model interactions',
      response.status
    );
  }
  return response.json();
}

// Flows
/** Server default on `GET /api/v1/flows` (`limit: int = 100`). */
export const FLOW_LIST_PAGE_SIZE = 100;
/** Stop paging so a broken skip cannot loop forever. */
export const FLOW_LIST_MAX_PAGES = 50;

/** Server maximum on `GET /api/v1/flows/summary` (`limit <= 500`). */
export const FLOW_SUMMARY_PAGE_SIZE = 500;

/**
 * One row per flow id. Offset paging with no ORDER BY can surface the
 * same flow on two pages when a row is inserted or renamed between
 * fetches; the first occurrence wins so a rename keeps a single name.
 * Rows with no id stay in the list (they cannot be keyed).
 */
export function uniqueFlowsById<T extends { id?: unknown }>(flows: T[]): T[] {
  const seen = new Set<string>();
  const unique: T[] = [];
  for (const flow of flows) {
    if (flow?.id == null || flow.id === '') {
      unique.push(flow);
      continue;
    }
    const key = String(flow.id);
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(flow);
  }
  return unique;
}

/** Statuses of an upstream execution that can start a chained flow. */
export type FlowExecutionTriggerStatus = 'succeeded' | 'failed';

/** Comparison a chained trigger applies to one field of the upstream result. */
export type FlowExecutionMatchOp =
  'eq' | 'ne' | 'in' | 'gt' | 'gte' | 'lt' | 'lte';

export type FlowExecutionMatchScalar = string | number | boolean;

/**
 * Optional gate on the upstream flow's result: `path` names a field of its
 * result.json. `in` takes a list of scalars, the ordering ops take a number.
 * The server accepts it only when the upstream flow enforces a result schema.
 */
export interface FlowExecutionMatch {
  path: string;
  op: FlowExecutionMatchOp;
  value: FlowExecutionMatchScalar | FlowExecutionMatchScalar[];
}

/**
 * `trigger_config.flow_execution` on a flow whose `trigger_event_source` is
 * `flow_execution` (#1417). Write either `upstream_flow` (a flow id or name,
 * write-only) or `upstream_flow_id`; a read returns `upstream_flow_id`.
 */
export interface FlowExecutionTriggerConfig {
  upstream_flow?: string;
  upstream_flow_id?: string;
  on_status: FlowExecutionTriggerStatus[];
  match?: FlowExecutionMatch;
}

export interface FlowSummary {
  revision?: number | null;
  id: string;
  account_id: string | null;
  name: string;
  description: string | null;
  icon: string | null;
  created_at: string;
  updated_at: string;
  trigger_event_source: string | null;
  trigger_event_types: string[] | null;
  ai_model_id: string | null;
  ai_model_name: string | null;
  model_health?: FlowModelHealth | null;
  agent_type: string;
  is_enabled: boolean;
  is_preset: boolean;
  source_preset_id: string | null;
  prompt_customized: boolean;
  tools_customized: boolean;
  preset_update_available: boolean;
  schedule_state: {
    active: boolean;
    type: string;
    description: string;
    timezone: string;
    next_run_at: string | null;
    cron?: string;
  } | null;
  execution_stats: Record<string, any> | null;
  /** Read-only review flow: only its CI identity may start it. */
  ci_only?: boolean;
  /** Set once retired: nothing starts it until it is restored (paused). */
  retired_at?: string | null;
}

/** List presentation metadata; statistics are opt-in, configurations omitted. */
export async function getFlowSummaries(
  options: {
    query?: string;
    signal?: AbortSignal;
    includeStats?: boolean;
    statsSince?: string;
    skip?: number;
    limit?: number;
  } = {}
): Promise<FlowSummary[]> {
  const params = new URLSearchParams();
  if (options.query) params.set('q', options.query);
  if (options.includeStats !== undefined) {
    params.set('include_stats', String(options.includeStats));
  }
  if (options.statsSince) params.set('stats_since', options.statsSince);
  if (options.skip !== undefined) params.set('skip', String(options.skip));
  if (options.limit !== undefined) params.set('limit', String(options.limit));
  const query = params.toString() ? `?${params.toString()}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/summary${query}`,
    options.signal
      ? { signal: options.signal, passive: true }
      : { profileScoped: !!options.statsSince }
  );
  if (!response.ok)
    throw new ApiError('Failed to fetch flow summaries', response.status);
  const rows = await response.json();
  return Array.isArray(rows) ? rows.map(withSafeIcon) : rows;
}

/** What the server narrows a list of flows by. */
export interface FlowListFilters {
  search?: string;
  /** Source preset ids and/or `custom`. */
  types?: readonly string[];
  statuses?: readonly string[];
  /** Start of the window that statistics and the `failing` status count. */
  statsSince?: string;
}

function flowListParams(filters: FlowListFilters): URLSearchParams {
  const params = new URLSearchParams();
  const search = filters.search?.trim();
  if (search) params.set('search', search);
  for (const type of filters.types ?? []) params.append('type', type);
  for (const status of filters.statuses ?? []) params.append('status', status);
  if (filters.statsSince) params.set('stats_since', filters.statsSince);
  return params;
}

export const FLOW_COST_REFUSED = 'Cost access required';

/**
 * One page of the flows list with its statistics, filtered and sorted by the
 * server, and how many flows match in all. `limit: 0` only counts.
 */
export async function getFlowSummaryPage(
  options: FlowListFilters & {
    /** Column ids, `-` first for descending; later ones break ties. */
    sort?: readonly string[];
    skip: number;
    limit: number;
    signal: AbortSignal;
  }
): Promise<{ flows: FlowSummary[]; total: number }> {
  const params = flowListParams(options);
  params.set('include_stats', String(options.limit > 0));
  params.set('skip', String(options.skip));
  params.set('limit', String(options.limit));
  for (const key of options.sort ?? []) params.append('sort', key);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/summary?${params}`,
    { signal: options.signal, passive: true }
  );
  if (!response.ok) {
    // Refusing an order by spend leaves the list itself readable.
    const detail =
      response.status === 403
        ? (await response.json().catch(() => null))?.detail
        : null;
    throw new ApiError(
      detail === FLOW_COST_REFUSED
        ? FLOW_COST_REFUSED
        : 'Failed to fetch flow summaries',
      response.status
    );
  }
  const rows = await response.json();
  if (!Array.isArray(rows)) throw new Error('Failed to fetch flows');
  const total = Number(response.headers.get('X-Total-Count') ?? NaN);
  return {
    flows: rows.map(withSafeIcon),
    total: Number.isFinite(total) ? total : options.skip + rows.length,
  };
}

/**
 * The account's flows.
 *
 * `statsSince` asks for the run counts and the spend of one window
 * (`execution_stats.runs`, `.failed`, `.cost`, `.last_run_at`). The flows
 * list states a single period, and counting runs client-side from a sample
 * of recent executions while reading spend from a separate range endpoint is
 * how a row came to say "No run in the last 30d" beside $0.33.
 *
 * `skip` and `limit` map to the list endpoint. Omitting them keeps the
 * server default of the first 100 rows.
 */
export async function getFlows(
  options: { statsSince?: string; skip?: number; limit?: number } = {}
): Promise<any[]> {
  const params = new URLSearchParams();
  if (options.statsSince) {
    params.set('stats_since', options.statsSince);
  }
  if (options.skip !== undefined) {
    params.set('skip', String(options.skip));
  }
  if (options.limit !== undefined) {
    params.set('limit', String(options.limit));
  }
  const query = params.toString() ? `?${params.toString()}` : '';
  const response = await fetchWithAuth(`${REST_API_PREFIX}/flows${query}`);
  if (!response.ok) {
    throw new Error('Failed to fetch flows');
  }
  const rows = await response.json();
  return Array.isArray(rows) ? rows.map(withSafeIcon) : rows;
}

/**
 * Every flow in the account, paging past the server default of 100.
 *
 * The callable-flows picker names an entry "not in this account" from this
 * list, so a truncated first page would invite the operator to clear a
 * valid row. Failures throw; callers must not treat them as an empty
 * account.
 */
export async function getAllFlows(
  options: { statsSince?: string; pageSize?: number } = {}
): Promise<{ flows: any[]; truncated: boolean }> {
  return pageFlows(
    (skip, limit) => getFlows({ statsSince: options.statsSince, skip, limit }),
    options.pageSize ?? FLOW_LIST_PAGE_SIZE
  );
}

/**
 * Page a collection until a short page, folding duplicate ids. Stops
 * after FLOW_LIST_MAX_PAGES pages and reports `truncated`, so a broken skip
 * cannot loop forever. A failed or malformed page throws.
 */
async function pageRows<T extends { id?: unknown }>(
  fetchPage: (skip: number, limit: number) => Promise<T[]>,
  pageSize: number
): Promise<{ rows: T[]; truncated: boolean }> {
  const rows: T[] = [];
  let skip = 0;
  for (let page = 0; page < FLOW_LIST_MAX_PAGES; page += 1) {
    const batch = await fetchPage(skip, pageSize);
    if (!Array.isArray(batch)) {
      throw new Error('Failed to fetch flows');
    }
    rows.push(...batch);
    if (batch.length < pageSize) {
      return { rows: uniqueFlowsById(rows), truncated: false };
    }
    skip += pageSize;
  }
  return { rows: uniqueFlowsById(rows), truncated: true };
}

async function pageFlows<T extends { id?: unknown }>(
  fetchPage: (skip: number, limit: number) => Promise<T[]>,
  pageSize: number
): Promise<{ flows: T[]; truncated: boolean }> {
  const { rows, truncated } = await pageRows(fetchPage, pageSize);
  return { flows: rows, truncated };
}

/**
 * Every flow in the account as summaries (id, name, agent, model, preset
 * flag), paging past one request's limit of 500.
 *
 * Pickers that only name flows use this instead of `getAllFlows`: the full
 * `/flows` rows carry every configuration plus execution statistics, which
 * made Flows > New wait 5.9 s on prod for a list of names (#1662).
 */
export async function getAllFlowSummaries(
  options: { pageSize?: number; signal?: AbortSignal } = {}
): Promise<{ flows: FlowSummary[]; truncated: boolean }> {
  return pageFlows(
    (skip, limit) =>
      getFlowSummaries({
        includeStats: false,
        skip,
        limit,
        signal: options.signal,
      }),
    options.pageSize ?? FLOW_SUMMARY_PAGE_SIZE
  );
}

export interface FlowChoice {
  id: string;
  name: string;
  chat_alias?: string | null;
  source_preset_id?: string | null;
  ci_project_ids?: string[];
  shared?: boolean;
  is_enabled?: boolean;
  agent_type?: string;
}

/**
 * Never offer a partial set of bindings or infer that a preset is missing.
 *
 * `select` names every flow the list shows for the same filters, with what a
 * bulk action has to know about each and nothing more.
 */
export async function getFlowChoices(
  purpose: 'ci' | 'chat' | 'select',
  filters: FlowListFilters & { signal?: AbortSignal } = {}
): Promise<FlowChoice[]> {
  const params = flowListParams(filters).toString();
  const result = await pageFlows<FlowChoice>(async (skip, limit) => {
    const response = await fetchWithAuth(
      `${REST_API_PREFIX}/flows/lookup?purpose=${purpose}&skip=${skip}&limit=${limit}${params && `&${params}`}`,
      filters.signal ? { signal: filters.signal } : undefined
    );
    if (!response.ok)
      throw new ApiError('Failed to load flow choices', response.status);
    return response.json();
  }, FLOW_SUMMARY_PAGE_SIZE);
  if (result.truncated) throw new Error('Too many flows to list safely.');
  return result.flows;
}

/** The ingress credential is available only on this action response. */
export async function rotateFlowWebhookSecret(flowId: string): Promise<{
  webhook_secret: string;
  webhook_secret_set: boolean;
  webhook_secret_hint: string | null;
  webhook_secret_rotated_at: string | null;
  /** The flow's configuration revision after the rotation. */
  revision?: number;
}> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${flowId}/webhook-secret/rotate`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      flowWriteErrorMessage(errorData, 'Failed to rotate webhook secret')
    );
  }
  return response.json();
}

export async function getFlow(
  flowId: string,
  signal?: AbortSignal
): Promise<any> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/flows/${flowId}`, {
    signal,
    profileScoped: true,
  });
  if (!response.ok) {
    // The status lets the flow page tell "outside your access" (403, 404)
    // from "could not read" without changing the words older pages show.
    throw new ApiError('Failed to fetch flow', response.status);
  }
  return withSafeIcon(await response.json());
}

/**
 * The reason a flow write was refused, as a sentence.
 *
 * The API refuses a write in two shapes: `detail` as a string (an explicit
 * refusal, such as a `callable_flows` entry that names no flow in the
 * account) and `detail` as a list of field errors from schema validation.
 * Stringifying the list yields "[object Object]", which turns a refusal that
 * names the offending entry into a generic failure on the form, so the list
 * is flattened into the messages it carries.
 */
export function flowWriteErrorMessage(
  errorData: unknown,
  fallback: string
): string {
  const detail = (errorData as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') return item;
        const record = (item || {}) as { msg?: unknown; loc?: unknown };
        const msg = typeof record.msg === 'string' ? record.msg : '';
        const loc = Array.isArray(record.loc)
          ? record.loc.filter((part) => part !== 'body').join('.')
          : '';
        return loc && msg ? `${loc}: ${msg}` : msg;
      })
      .filter((message) => Boolean(message));
    if (messages.length > 0) return messages.join('; ');
  }
  return fallback;
}

/**
 * Flow write fields copied from the OpenAPI `FlowCreate` and `FlowUpdate`
 * schemas (`review_instructions`, maxLength 32768).
 *
 * Null clears a saved policy. The reviewer prompt keeps the first 16,384
 * characters and drops the rest.
 */
export interface FlowWrite {
  review_instructions?: string | null;
  [key: string]: unknown;
}

export async function createFlow(flow: FlowWrite): Promise<any> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/flows', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(flow),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(flowWriteErrorMessage(errorData, 'Failed to create flow'));
  }
  return response.json();
}

/**
 * A conditional flow write was refused because the flow changed after it was
 * read (HTTP 412). Nothing was saved; `currentRevision` is the flow's
 * revision now.
 */
export class FlowRevisionConflictError extends Error {
  readonly currentRevision: number | null;

  constructor(currentRevision: number | null) {
    super(
      'This flow was changed after you opened it, so nothing was saved. ' +
        'Your edits are still in the form. Reload the latest version to ' +
        'see the other change, then make your edit again.'
    );
    this.name = 'FlowRevisionConflictError';
    this.currentRevision = currentRevision;
  }
}

export interface FlowWriteOptions extends Pick<AuthFetchOptions, 'noReplay'> {
  /**
   * The flow revision the change was made against. When set, the write is
   * sent with `If-Match` and refused with FlowRevisionConflictError if the
   * flow has changed since.
   */
  revision?: number | null;
}

export async function updateFlow(
  flowId: string,
  flow: FlowWrite,
  options: FlowWriteOptions = {}
): Promise<any> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
  };
  if (typeof options.revision === 'number') {
    headers['If-Match'] = `"${options.revision}"`;
  }
  const response = await fetchWithAuth(`${REST_API_PREFIX}/flows/${flowId}`, {
    noReplay: options.noReplay,
    method: 'PUT',
    headers,
    body: JSON.stringify(flow),
  });
  if (response.status === 412) {
    const errorData = await response.json().catch(() => ({}));
    const current = errorData?.detail?.current_revision;
    throw new FlowRevisionConflictError(
      typeof current === 'number' ? current : null
    );
  }
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(flowWriteErrorMessage(errorData, 'Failed to update flow'));
  }
  return response.json();
}

export async function deleteFlow(
  flowId: string,
  request: Pick<AuthFetchOptions, 'isCurrent' | 'noReplay'> = {}
) {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/flows/${flowId}`, {
    ...request,
    method: 'DELETE',
  });
  if (!response.ok) {
    // Surface the server's reason (e.g. 409: stop active executions first).
    const errorData = await response.json().catch(() => ({}));
    throw new Error(errorData.detail || 'Failed to delete flow');
  }
}

export interface SchedulePreview {
  type: string;
  description: string;
  timezone: string;
  next_run_times: string[];
}

/**
 * Preview a flow schedule trigger configuration.
 *
 * Returns a human-readable description and the next few run times.
 * Invalid configurations (bad cron, below the minimum interval, unknown
 * timezone) are rejected by the backend with a 422; the validation
 * message is surfaced as the thrown Error's message so callers can show
 * it inline.
 */
export async function previewFlowSchedule(
  scheduleConfig: unknown
): Promise<SchedulePreview> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/flows/schedule/preview',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ schedule_config: scheduleConfig }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractValidationMessage(errorData));
  }
  return response.json();
}

/**
 * Extract a readable message from a FastAPI error body.
 *
 * 422 validation errors carry `detail` as a list of {loc, msg, ...};
 * other errors carry `detail` as a string.
 */
function extractValidationMessage(errorData: any): string {
  const detail = errorData?.detail;
  if (typeof detail === 'string') {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((item: any) =>
        String(item?.msg || 'Invalid value').replace(/^Value error,\s*/, '')
      )
      .join('; ');
  }
  return 'Invalid schedule configuration';
}

/** Older servers expose only the full catalog. */
export async function getFlowPresetSummaries(): Promise<any[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/flows/presets/summary'
  );
  if (response.status === 404) return getFlowPresets();
  if (!response.ok) throw new Error('Failed to fetch preset summaries');
  const rows = await response.json();
  if (!Array.isArray(rows)) throw new Error('Invalid preset catalog');
  return rows.map(withSafeIcon);
}

export async function getFlowPreset(id: string): Promise<any> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/flows/presets/' + encodeURIComponent(id)
  );
  if (!response.ok) throw new Error('Failed to fetch preset');
  const preset = await response.json();
  if (preset?.id !== id) throw new Error('Invalid preset');
  return withSafeIcon(preset);
}

export async function getFlowRepositoryProject(id: string): Promise<Project> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/projects/' + encodeURIComponent(id)
  );
  if (!response.ok)
    throw Object.assign(new Error('Failed to fetch repository project'), {
      status: response.status,
    });
  return response.json();
}

/** Change only a project's repository binding. Other settings stay as saved. */
export async function saveRepositoryBinding(
  projectId: string,
  repositoryBindings: RepositoryBinding[]
): Promise<Project> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/projects/${encodeURIComponent(projectId)}/repository-binding`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ repository_bindings: repositoryBindings }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      trackerErrorDetail(body, 'Could not save the repository. Try again.')
    );
  }
  return response.json();
}

export async function getFlowPresets(): Promise<any[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/flows/presets');
  if (!response.ok) {
    throw new Error('Failed to fetch flow presets');
  }
  const rows = await response.json();
  return Array.isArray(rows) ? rows.map(withSafeIcon) : rows;
}

/** One page of executions plus how many rows the filters matched. */
export interface FlowExecutionsPage {
  rows: any[];
  /**
   * `X-Total-Count` from the server, or null when it did not send one (an
   * older API). The console says "25 of 1,412 executions" only when it has
   * the number, never a guess.
   */
  total: number | null;
}

export async function getFlowExecutionsPage(options?: {
  part?: 'page' | 'count';
  limit?: number;
  skip?: number;
  flowId?: string;
  status?: string | string[];
  /** Statuses to leave out server-side ("Hide skipped" sends SKIPPED). */
  excludeStatus?: string[];
  search?: string;
  startedAfter?: string;
  signal?: AbortSignal;
}): Promise<FlowExecutionsPage> {
  const params = new URLSearchParams();
  if (options?.part) params.set('part', options.part);
  if (options?.limit !== undefined) {
    params.set('limit', options.limit.toString());
  }
  if (options?.skip !== undefined) {
    params.set('skip', options.skip.toString());
  }
  if (options?.flowId) {
    params.set('flow_id', options.flowId);
  }
  if (options?.status !== undefined) {
    const statuses = Array.isArray(options.status)
      ? options.status
      : [options.status];
    for (const status of statuses) {
      params.append('status', status);
    }
  }
  for (const status of options?.excludeStatus || []) {
    params.append('exclude_status', status);
  }
  if (options?.search) {
    params.set('search', options.search);
  }
  if (options?.startedAfter) {
    params.set('started_after', options.startedAfter);
  }
  const queryString = params.toString();
  const url = `${REST_API_PREFIX}/flows/executions${queryString ? `?${queryString}` : ''}`;
  const response = await fetchWithAuth(url, { signal: options?.signal });
  if (!response.ok) {
    throw new ApiError('Failed to fetch flow executions', response.status);
  }
  const rows = await response.json();
  const header = response.headers?.get?.('X-Total-Count');
  const parsed = header === null || header === undefined ? NaN : Number(header);
  return {
    rows: Array.isArray(rows) ? [...rows] : [],
    total: Number.isFinite(parsed) ? parsed : null,
  };
}

export async function getFlowExecutions(options?: {
  part?: 'page';
  limit?: number;
  skip?: number;
  flowId?: string;
  status?: string | string[];
  search?: string;
  startedAfter?: string;
}): Promise<any[]> {
  const page = await getFlowExecutionsPage(options);
  return page.rows;
}

/** One run in a delegation tree, as the server lists it (#634). */
export interface ExecutionTreeNode {
  cost_withheld?: boolean;
  id: string;
  flow_id: string;
  flow_name?: string | null;
  /** What the caller asked this child to do, when it passed a label. */
  label?: string | null;
  status: string;
  start_time: string;
  end_time?: string | null;
  failure_category?: string | null;
  /** The category, or the exact limit that stopped the run. */
  failure_cause?: string | null;
  /** Which row this one hangs under; null only on a lineage root. */
  parent_execution_id?: string | null;
  delegation_depth?: number;
  estimated_cost?: number | null;
  total_tokens?: number | null;
  tool_calls_count?: number | null;
}

/** Status counts and totals over a set of runs, shared with batch listings. */
export interface ExecutionRollup {
  total: number;
  by_status: Record<string, number>;
  completed: number;
  total_tokens?: number | null;
  total_estimated_cost?: number | null;
  total_tool_calls: number;
}

/**
 * What one run delegated, plus the rollup over it.
 *
 * `execution` carries the run's own cost and `rollup` covers its descendants
 * only: the two numbers answer different questions and are never summed.
 */
export interface ExecutionTree {
  execution_id: string;
  root_execution_id: string;
  execution: ExecutionTreeNode;
  executions: ExecutionTreeNode[];
  rollup: ExecutionRollup;
  truncated?: boolean;
}

export async function getExecutionTree(
  executionId: string,
  signal?: AbortSignal
): Promise<ExecutionTree> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/tree`,
    { signal }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch the execution tree');
  }
  return response.json();
}

export async function getFlowExecution(
  executionId: string,
  signal?: AbortSignal
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}`,
    { signal }
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch flow execution', response.status);
  }
  return response.json();
}

/**
 * Publish, or publish again, the review and commit status of a finished
 * read-only review (`POST /flows/executions/{id}/platform-review`). No body:
 * the target comes from the execution's own binding. Idempotent.
 *
 * Throws with the server's reason code (`detail.code`) on 409, for example
 * `execution_not_finished`, and a PermissionError message on 403.
 */
export async function publishExecutionPlatformReview(
  executionId: string
): Promise<{ execution_id: string; platform_review: any }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/platform-review`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = (body as { detail?: unknown })?.detail;
    const code =
      detail && typeof detail === 'object'
        ? (detail as { code?: unknown }).code
        : undefined;
    const error = new Error(
      typeof detail === 'string' && detail
        ? detail
        : typeof code === 'string'
          ? code
          : 'Failed to publish the review'
    ) as Error & { code?: string; status?: number };
    if (typeof code === 'string') error.code = code;
    error.status = response.status;
    throw error;
  }
  return response.json();
}

/** Small authoritative state and cursor, for realtime gap recovery. */
export async function getFlowExecutionLifecycle(
  executionId: string,
  signal?: AbortSignal
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flow-executions/${executionId}/lifecycle`,
    { signal }
  );
  if (!response.ok)
    throw new ApiError(
      'Failed to recover execution lifecycle',
      response.status
    );
  return response.json();
}

export type ContinuationRecoveryMode =
  'native_resume' | 'published_branch_handoff';

export interface FlowContinuationPreview {
  execution_id: string;
  flow_id: string;
  pr_url: string;
  branch: string;
  head_sha: string;
  feedback_enabled: boolean;
  feedback_readable: boolean;
  feedback_blocked_reason: string | null;
  artifact_upload_enabled: boolean;
  native_resume_available: boolean;
  native_resume_expires_at?: string | null;
  existing_thread_id: string | null;
  existing_thread_state?: string | null;
  native_reactivation_available?: boolean;
  allowed_recovery_modes: ContinuationRecoveryMode[];
  warnings: string[];
}

export interface FlowContinuationResult {
  thread_id: string;
  state: string;
  pr_url: string;
  recovery_mode: ContinuationRecoveryMode;
}

export class FlowContinuationError extends Error {
  constructor(
    message: string,
    public readonly status: number
  ) {
    super(message);
  }
}

async function continuationResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new FlowContinuationError(
      typeof error.detail === 'string'
        ? error.detail
        : 'Unable to configure PR follow-up.',
      response.status
    );
  }
  return response.json();
}

export async function previewFlowContinuation(
  executionId: string,
  publication?: { pr_url: string; branch: string }
): Promise<FlowContinuationPreview> {
  const query = publication ? `?${new URLSearchParams(publication)}` : '';
  return continuationResponse(
    await fetchWithAuth(
      `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/continuation${query}`
    )
  );
}

export async function adoptFlowContinuation(
  executionId: string,
  options: {
    recovery_mode: ContinuationRecoveryMode;
    expected_head_sha: string;
    acknowledge_fresh_conversation: boolean;
    pr_url?: string;
    branch?: string;
  }
): Promise<FlowContinuationResult> {
  return continuationResponse(
    await fetchWithAuth(
      `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/continuation`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(options),
      }
    )
  );
}

export async function getFlowExecutionMetrics(
  executionId: string,
  signal?: AbortSignal
): Promise<{
  tool_calls: number;
  api_requests: number;
  token_usage: {
    total_tokens: number;
    input_tokens: number;
    output_tokens: number;
  };
  estimated_cost: number | null;
  has_pricing: boolean;
  cost_withheld?: boolean;
  execution_id?: string;
  flow_id?: string;
  cost_is_partial?: boolean;
}> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/metrics`,
    { signal, passive: true }
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch execution metrics', response.status);
  }
  return response.json();
}

export async function getFlowExecutionLogs(
  executionId: string,
  options?: {
    tail?: number;
    skip?: number;
    limit?: number;
    /** `false` adds model call rows, which the gateway-events endpoint has. */
    excludeModelCalls?: boolean;
    signal?: AbortSignal;
  }
): Promise<{
  logs: any[];
  source: 'container' | 'database';
  has_more?: boolean;
}> {
  const params = new URLSearchParams();
  if (options?.tail !== undefined)
    params.append('tail', options.tail.toString());
  if (options?.skip !== undefined)
    params.append('skip', options.skip.toString());
  if (options?.limit !== undefined)
    params.append('limit', options.limit.toString());
  if (options?.excludeModelCalls !== undefined)
    params.append('exclude_model_calls', String(options.excludeModelCalls));

  const queryString = params.toString();
  const url = `${REST_API_PREFIX}/flows/executions/${executionId}/logs${queryString ? `?${queryString}` : ''}`;

  const response = await fetchWithAuth(url, { signal: options?.signal });
  if (!response.ok) {
    throw new ApiError('Failed to fetch execution logs', response.status);
  }
  return response.json();
}

/** One CLI session the runner's usage hook observed during a host run. */
export interface HostExecSession {
  conversation_id: string | null;
  source: string | null;
  runtime_session_id: string | null;
  event_count: number;
  event_types: Record<string, number>;
  first_event_at: string | null;
  last_event_at: string | null;
  models: string[];
}

/** Hook sessions and seat usage linked to a host-exec flow execution. */
export interface HostExecSessionsResponse {
  execution_id: string;
  sessions: HostExecSession[];
  event_count: number;
  premium_requests: number | null;
  gateway_metered: boolean;
}

export async function getFlowExecutionHostSessions(
  executionId: string,
  signal?: AbortSignal
): Promise<HostExecSessionsResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/host-sessions`,
    { signal }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch host execution sessions');
  }
  return response.json();
}

export async function getFlowExecutionGatewayEvents(
  executionId: string,
  tail?: number,
  metadataOnly: boolean = false,
  modelCallsOnly: boolean = false,
  page: {
    /**
     * `delta`: the transcript's bounded page. History an older call on the
     * page already carried is left out and bodies the transcript never reads
     * are dropped (#1208).
     */
    history?: 'full' | 'delta';
    /** With `history: 'delta'`, keep at most the last N messages per call. */
    historyWindow?: number;
    /** Keyset cursor: only rows older than this event id. */
    before?: string;
    signal?: AbortSignal;
  } = {}
): Promise<FlowGatewayEventsResponse> {
  const params = new URLSearchParams();
  if (tail !== undefined) params.append('tail', tail.toString());
  if (metadataOnly) params.append('metadata_only', 'true');
  if (modelCallsOnly) params.append('model_calls_only', 'true');
  if (page.history === 'delta') params.append('history', 'delta');
  if (page.historyWindow !== undefined)
    params.append('history_window', page.historyWindow.toString());
  if (page.before) params.append('before', page.before);
  const paramsStr = params.toString() ? `?${params.toString()}` : '';

  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/gateway-events${paramsStr}`,
    { signal: page.signal }
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch execution gateway events',
      response.status
    );
  }
  return response.json();
}

export async function getFlowExecutionGatewayEvent(
  executionId: string,
  eventId: string,
  signal?: AbortSignal
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/gateway-events/${eventId}`,
    { signal }
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch execution gateway event',
      response.status
    );
  }
  return response.json();
}

export async function triggerFlowExecution(
  flowId: string,
  triggerEventData?: Record<string, any>,
  options: Pick<AuthFetchOptions, 'isCurrent' | 'noReplay'> & {
    revision?: number;
  } = {}
): Promise<any> {
  const { revision, ...request } = options;
  const headers: Record<string, string> = {};
  if (triggerEventData) headers['Content-Type'] = 'application/json';
  if (revision !== undefined) headers['If-Match'] = '"' + revision + '"';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${flowId}/trigger`,
    {
      ...request,
      method: 'POST',
      headers: Object.keys(headers).length ? headers : undefined,
      body: triggerEventData ? JSON.stringify(triggerEventData) : undefined,
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      typeof body?.detail === 'string'
        ? body.detail
        : 'Failed to trigger flow execution'
    );
  }
  return response.json();
}

/**
 * Dry run of a flow's pre-check (#2541): the decision it would make now.
 *
 * Nothing is recorded and no agent starts. Pass a draft to evaluate the
 * form's unsaved pre-check against the flow's saved projects.
 */
export async function evaluateFlowPrecheck(
  flowId: string,
  precheck?: FlowPrecheck | null
): Promise<PrecheckEvaluation> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/${flowId}/precheck/evaluate`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(precheck ? { precheck } : {}),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail) && detail[0]?.msg
          ? String(detail[0].msg)
          : 'Could not evaluate the pre-check';
    throw new Error(message);
  }
  return response.json();
}

export type RunPresetSlug =
  | 'automated-issue-implementation'
  | 'pull-request-reviewer'
  | 'issue-triage-assistant';

export interface RunPresetTarget {
  kind: 'issue' | 'pull_request';
  issue_id?: string;
  project_id?: string;
  number?: number;
}

export interface RunPresetItemResult {
  issue_id?: string | null;
  issue_key?: string | null;
  project_id?: string | null;
  number?: number | null;
  execution_id?: string | null;
  execution_status?: string | null;
  execution_url?: string | null;
  error?: string | null;
  // The request reused an existing run, which may already be complete.
  coalesced?: boolean | null;
}

export interface RunPresetResponse {
  execution_id: string | null;
  flow_id: string;
  flow_name: string;
  flow_created: boolean;
  execution_url: string | null;
  results?: RunPresetItemResult[] | null;
}

export class RunPresetError extends Error {
  status: number;
  code?: string;
  flowName?: string;
  flowId?: string;

  constructor(
    message: string,
    status: number,
    extras?: { code?: string; flowName?: string; flowId?: string }
  ) {
    super(message);
    this.name = 'RunPresetError';
    this.status = status;
    this.code = extras?.code;
    this.flowName = extras?.flowName;
    this.flowId = extras?.flowId;
  }
}

export async function runPresetOnTarget(body: {
  preset_slug: RunPresetSlug;
  target?: RunPresetTarget;
  targets?: RunPresetTarget[];
  confirm_create?: boolean;
}): Promise<RunPresetResponse> {
  const payload: {
    preset_slug: RunPresetSlug;
    target?: RunPresetTarget;
    targets?: RunPresetTarget[];
    confirm_create: boolean;
  } = {
    preset_slug: body.preset_slug,
    confirm_create: body.confirm_create ?? false,
  };
  if (body.targets) {
    payload.targets = body.targets;
  } else {
    payload.target = body.target;
  }
  const response = await fetchWithAuth(REST_API_PREFIX + '/flows/run-preset', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (response.ok) {
    return response.json();
  }
  const errorData = await response.json().catch(() => ({}));
  const detail = errorData?.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    throw new RunPresetError(
      detail.message ||
        detail.code ||
        extractErrorMessage(errorData, 'Run failed'),
      response.status,
      {
        code: detail.code,
        flowName: detail.flow_name,
        flowId: detail.flow_id,
      }
    );
  }
  throw new RunPresetError(
    extractErrorMessage(errorData, 'Failed to run preset'),
    response.status
  );
}

export async function getRunners(
  purpose?: 'sessions',
  signal?: AbortSignal
): Promise<RunnerRecord[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/runners' + (purpose ? '?purpose=sessions' : ''),
    signal ? { signal } : undefined
  );
  if (!response.ok) {
    throw new Error('Failed to fetch runners');
  }
  return response.json();
}

/** One runner as the caller may see it (owner and admins get host details). */
export async function getRunner(runnerId: string): Promise<RunnerRecord> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${encodeURIComponent(runnerId)}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch runner');
  }
  return response.json();
}

export interface RunnerRecord {
  shared_with_me?: boolean;
  owner_name?: string | null;
  workstation_fingerprint?: string | null;
  paused?: boolean;
  accept_untagged?: boolean;
  id: string;
  name: string;
  hostname?: string | null;
  os?: string | null;
  arch?: string | null;
  labels?: string[];
  /** One-shot CI runner: its row disappears when the job ends. */
  ephemeral?: boolean;
  status: string;
  last_heartbeat?: string | null;
  current_execution_id?: string | null;
  /** Slots the account allows on this runner. */
  concurrency?: number | null;
  /** Slots the connected runner process reports it can fill. */
  reported_concurrency?: number | null;
  /** The lower of the two: what dispatch may actually use. */
  capacity?: number | null;
  running_count?: number | null;
  running_execution_ids?: string[] | null;
  registered_by_email?: string | null;
  registered_by_user_id?: string | null;
  /** Whether the owner approves each flow before it runs here. */
  flow_execution_consent?: 'ask_me' | 'always' | 'never';
  capabilities?: {
    /** The runner's discovery schedule and what its last report covered. */
    discovery_status?: RunnerDiscoveryStatus;
    discovery_failure?: {
      reason: string;
      http_status?: number;
      next_attempt: string;
    };
    host_exec_profiles?: Array<{
      name?: string;
      capabilities?: string[];
      models?: string[];
    }>;
  } | null;
  /** Harnesses the runner host reports; null for runners that predate it. */
  harness_inventory?: HarnessInventory | null;
  harness_inventory_updated_at?: string | null;
  /** Server-derived presence (#1506): online, busy, idle, asleep, offline. */
  presence?: string | null;
  /** When the current presence state began. */
  presence_since?: string | null;
}

export interface HarnessInventoryEntry {
  harness: string;
  display_name: string;
  /** Owner and account admins only. */
  version?: string | null;
  login_state: 'signed_in' | 'signed_out' | 'unknown' | 'not_applicable';
  login_source: string;
  /** Owner and account admins only. */
  account_host?: string | null;
  governance: 'governed' | 'partial' | 'ungoverned' | 'unknown';
  support_level: 'flows_and_sessions' | 'flows_only' | 'presence_only';
  enabled: boolean;
  sessions_enabled: boolean;
  session_mode: string;
  billing: 'seat' | 'metered' | 'unknown';
  models: Array<{ id: string; source: string }>;
  generated_profile?: string | null;
  capabilities: string[];
}

export interface HarnessInventory {
  schema: number;
  generated_at: string;
  hash: string;
  entries: HarnessInventoryEntry[];
  herdr?: {
    protocol: number;
    observe_enabled: boolean;
    prompt_enabled: boolean;
    observed_at: string;
    status?: string;
    agents: Array<{
      harness_kind: string;
      harness_session_id: string;
      cwd?: string | null;
      multiplexer: 'herdr';
      workspace_id: string;
      workspace_label: string | null;
      tab_id: string;
      tab_label: string | null;
      pane_id: string;
      terminal_title: string | null;
      pane_label?: string | null;
      state: string;
      runtime_session_id: string | null;
      managed: boolean;
    }>;
  } | null;
}

/** One model a harness can run, with how many eligible runners list it. */
export interface HarnessModelOption {
  id: string;
  source: string;
  runners_online: number;
}

/** One runner reporting a harness, for the optional runner pin. */
export interface HarnessRunnerOption {
  shared_with_me?: boolean;
  owner_name?: string | null;
  id: string;
  name: string;
  online: boolean;
  eligible: boolean;
  reason?: string | null;
}

/** A routable harness across the runners the caller may use (#1481). */
export interface HarnessOption {
  harness: string;
  display_name: string;
  agent_type: string;
  billing: string;
  models: HarnessModelOption[];
  runners_online: number;
  runners_total: number;
  runners: HarnessRunnerOption[];
}

/** Harness + model choices for the flow editor, from runner inventories. */
export async function getFlowHarnessOptions(): Promise<HarnessOption[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/flows/harness-options'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch harness options');
  }
  const body = await response.json();
  return Array.isArray(body?.harnesses) ? body.harnesses : [];
}

/** Pause new work or opt a runner into untagged jobs. */
export async function updateRunnerScheduling(
  runnerId: string,
  settings: { paused?: boolean; accept_untagged?: boolean }
): Promise<RunnerRecord> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${runnerId}/scheduling`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(settings),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update runner scheduling')
    );
  }
  return response.json();
}

/** Owner only: decide whether flows on this runner need their approval. */
export async function updateRunnerConsent(
  runnerId: string,
  flowExecutionConsent: 'ask_me' | 'always' | 'never'
): Promise<RunnerRecord> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${runnerId}/consent`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ flow_execution_consent: flowExecutionConsent }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Could not change the flow run setting')
    );
  }
  return response.json();
}

/** A runner owner's standing "always allow this flow on this runner" grant. */
export interface RunnerFlowGrant {
  id: string;
  runner_id: string;
  runner_name?: string | null;
  flow_id: string;
  flow_name?: string | null;
  approval_request_id?: string | null;
  created_at: string;
}

async function grantRequest<T>(
  path: string,
  init: RequestInit,
  fallback: string
): Promise<T> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}${path}`, init);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, fallback));
  }
  return response.json();
}

/** Always allow a flow on a runner, from an owner consent approval or by id. */
export function createRunnerFlowGrant(
  runnerId: string,
  body: { approval_request_id?: string; flow_id?: string }
): Promise<RunnerFlowGrant> {
  return grantRequest(
    `/runners/${runnerId}/flow-grants`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    'Could not save the always-allow grant'
  );
}

/** Active grants: one runner's when given, else every runner the user owns. */
export function listRunnerFlowGrants(
  runnerId?: string
): Promise<RunnerFlowGrant[]> {
  return grantRequest(
    runnerId ? `/runners/${runnerId}/flow-grants` : '/runner-flow-grants',
    {},
    'Could not load always-allowed flows'
  );
}

/** Revoke a grant; the next run of the flow asks the owner again. */
export function revokeRunnerFlowGrant(
  grantId: string
): Promise<RunnerFlowGrant> {
  return grantRequest(
    `/runner-flow-grants/${grantId}`,
    { method: 'DELETE' },
    'Could not revoke the grant'
  );
}

/** Raise or lower how many executions a runner may hold at once. */
export async function updateRunnerConcurrency(
  runnerId: string,
  concurrency: number
): Promise<RunnerRecord> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${runnerId}/concurrency`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ concurrency }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update runner concurrency')
    );
  }
  return response.json();
}

/** Raised when the server refuses to delete a runner that holds leases. */
export class RunnerHasLeasesError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'RunnerHasLeasesError';
  }
}

export interface RunnerDeleteResult {
  id: string;
  deleted: boolean;
  halted_execution_ids: string[];
}

/**
 * Delete a persistent runner. Without ``force`` the server answers 409
 * while the runner holds an execution; with it those executions are halted.
 */
export async function deleteRunner(
  runnerId: string,
  force = false
): Promise<RunnerDeleteResult> {
  const query = force ? '?force=true' : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${encodeURIComponent(runnerId)}${query}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    const message = extractErrorMessage(errorData, 'Failed to delete runner');
    if (response.status === 409) {
      throw new RunnerHasLeasesError(message);
    }
    throw new Error(message);
  }
  return response.json();
}

/**
 * Issue a new token for a runner. The old token stops working at once and
 * the connected runner is disconnected. The response carries the new token
 * a single time.
 */
export async function rotateRunnerToken(
  runnerId: string
): Promise<RunnerRecord & { token: string }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runners/${encodeURIComponent(runnerId)}/token`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to rotate runner token')
    );
  }
  return response.json();
}

// Remote harness sessions on personal runners (#1483). The same endpoints
// serve the mobile apps later.

export interface RunnerSessionHarnessOption {
  harness: string;
  display_name: string;
  session_mode: string;
  models: Array<{ id: string; source: string }>;
  available?: boolean;
  unavailable_reason?: string | null;
}

export interface RunnerSessionDirectoryOption {
  id: string;
  label: string;
  mode: string;
  harnesses?: string[] | 'all';
}

export interface RunnerSessionCheckoutSource {
  tracker_id: string;
  tracker_name?: string | null;
  provider: 'bitbucket_cloud' | 'github' | string;
  repositories: Array<{ full_name: string; default_branch?: string | null }>;
}

export interface RunnerSessionOptions {
  runner_id: string;
  online: boolean;
  sessions_available?: boolean;
  harnesses: RunnerSessionHarnessOption[];
  authorized_directories: RunnerSessionDirectoryOption[];
  checkout_sources: RunnerSessionCheckoutSource[];
  limits: {
    max_concurrent: number;
    active: number;
    idle_timeout_seconds: number;
  };
}

export type RunnerSessionWorkspace =
  | { kind: 'authorized_directory'; id: string }
  | {
      kind: 'tracker_checkout';
      tracker_id: string;
      repository: string;
      ref?: string | null;
    };

export interface RunnerSessionStartBody {
  harness: string;
  model?: string | null;
  workspace: RunnerSessionWorkspace;
  first_prompt?: string | null;
  title?: string | null;
}

export interface RunnerSessionStarted {
  session_id: string;
  remote_session_id: string;
  state: string;
}

/** A refusal from the remote session API, with its machine-readable code. */
export class RunnerSessionApiError extends Error {
  readonly code: string | null;
  readonly status: number;

  constructor(message: string, code: string | null, status: number) {
    super(message);
    this.name = 'RunnerSessionApiError';
    this.code = code;
    this.status = status;
  }
}

async function runnerSessionRequest<T>(
  path: string,
  fallback: string,
  init?: RequestInit,
  ownerConsent = false,
  onPending?: (approvalId: string) => void
): Promise<T> {
  const response = ownerConsent
    ? await ownerConsentRequest(fetchWithAuth, path, init!, { onPending })
    : await fetchWithAuth(path, init);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    const code =
      errorData?.detail && typeof errorData.detail.code === 'string'
        ? errorData.detail.code
        : null;
    throw new RunnerSessionApiError(
      extractErrorMessage(errorData, fallback),
      code,
      response.status
    );
  }
  return response.json();
}

export function getRunnerSessionOptions(
  runnerId: string
): Promise<RunnerSessionOptions> {
  return runnerSessionRequest(
    `${REST_API_PREFIX}/runners/${encodeURIComponent(runnerId)}/session-options`,
    'Failed to load session options'
  );
}

export function startRunnerSession(
  runnerId: string,
  body: RunnerSessionStartBody,
  signal?: AbortSignal,
  onPending?: (approvalId: string) => void
): Promise<RunnerSessionStarted> {
  return runnerSessionRequest(
    `${REST_API_PREFIX}/runners/${encodeURIComponent(runnerId)}/sessions`,
    'Failed to start the session',
    {
      signal,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    },
    true,
    onPending
  );
}

export function sendRunnerSessionTurn(
  sessionId: string,
  text: string
): Promise<{ turn_id: string; state: string }> {
  return runnerSessionRequest(
    `${REST_API_PREFIX}/runner-sessions/${encodeURIComponent(sessionId)}/turns`,
    'Failed to send the message',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }
  );
}

export function stopRunnerSession(
  sessionId: string,
  mode: 'graceful' | 'kill' = 'graceful'
): Promise<{ session_id: string; state: string }> {
  return runnerSessionRequest(
    `${REST_API_PREFIX}/runner-sessions/${encodeURIComponent(sessionId)}/stop`,
    'Failed to stop the session',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    }
  );
}

/** How a line typed on a runtime session is delivered (GET .../control). */
export interface RuntimeSessionControl {
  herdr?: boolean;
  /** Server-owned wording. Selection UI must not infer delivery from activity. */
  delivery_preview?: {
    state: 'delivered_now' | 'next_step' | 'resumes_session' | 'unavailable';
    description: string;
  };
  runtime_session_id: string;
  mode: 'command' | 'note';
  reason_code:
    | 'session_ended'
    | 'not_managed'
    | 'unsupported_kind'
    | 'agent_inactive'
    | 'no_control_plugin'
    | 'control_offline'
    | 'terminal_session'
    | 'turn_in_progress'
    | 'agent_blocked'
    | 'herdr_unavailable'
    | 'session_owner_unknown'
    | 'session_directory_unknown'
    | 'sidecar_update_required'
    | 'session_unavailable'
    | 'runner_away'
    | null;
  reason: string | null;
  /** `turn` when a line starts an agent turn, `note` when it is a note. */
  delivery?: 'turn' | 'note';
  send_path: string | null;
  managed_agent_id: string | null;
  agent_name: string | null;
  agent_kind: string | null;
}

export async function getRuntimeSessionControl(
  runtimeSessionId: string
): Promise<RuntimeSessionControl> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${encodeURIComponent(runtimeSessionId)}/control`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new ControlRequestError(
      response.status,
      extractErrorMessage(errorData, 'Failed to read the session control mode')
    );
  }
  return response.json();
}

/**
 * The runner session a server-named ``send_path`` points at, or null.
 *
 * Mirrors ``runnerSessionSendPathRe`` in the CLI's attach command: a control
 * response may only ever send to the runner session turn endpoint.
 */
const RUNNER_TURN_PATH_RE =
  /^\/api\/v1\/runner-sessions\/([0-9a-fA-F-]{36})\/turns$/;

export function runnerTurnSessionId(
  sendPath: string | null | undefined
): string | null {
  const match = RUNNER_TURN_PATH_RE.exec(sendPath || '');
  return match ? match[1] : null;
}

export async function sendCommandToExecution(
  executionId: string,
  command: string,
  payload?: any
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${executionId}/command`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command, payload }),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to send command to execution');
  }
}

export async function recoverNativeReview(
  executionId: string,
  signal: AbortSignal,
  isCurrent: () => boolean,
  pausedProjectRevision?: number | null
): Promise<{ id: string; flow_id: string }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/recover-native-review${pausedProjectRevision == null ? '' : `?paused_project_revision=${pausedProjectRevision}`}`,
    { method: 'POST', signal, retryAuth: false, isCurrent }
  );
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    // Most refusals carry a sentence; a credential refusal carries an object.
    const detail =
      typeof error.detail === 'string'
        ? error.detail
        : typeof error.detail?.message === 'string'
          ? error.detail.message
          : 'Failed to recover the GitHub App review';
    throw Object.assign(new Error(detail), { status: response.status });
  }
  return response.json();
}

export async function retryFlowExecution(
  executionId: string,
  isCurrent: () => boolean
): Promise<{ id?: string; flow_id?: string; retry_of_execution_id?: string }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/retry`,
    {
      method: 'POST',
      redirect: 'error',
      noReplay: true,
      retryAuth: false,
      isCurrent,
    }
  );
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || 'Failed to retry flow execution');
  }
  return response.json();
}

export async function cloneFlowPreset(presetId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/presets/${presetId}/clone`,
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to clone flow preset');
  }
  return response.json();
}

/** Page all visible projects for CI using the same bounds as flow choices. */
export async function getCiProjects(): Promise<Project[]> {
  const result = await pageRows(
    (offset, limit) => listProjects({ offset, limit }),
    1000
  );
  if (result.truncated) throw new Error('Too many projects to list safely.');
  return result.rows;
}

export async function listProjects(options?: {
  organizationId?: string;
  limit?: number;
  offset?: number;
}): Promise<Project[]> {
  const params = new URLSearchParams();
  if (options?.offset) params.set('offset', String(options.offset));
  if (options?.organizationId) {
    params.set('organization_id', options.organizationId);
  }
  if (options?.limit) {
    params.set('limit', String(options.limit));
  } else {
    params.set('limit', '1000');
  }
  const query = params.toString();
  const response = await fetchWithAuth(
    query
      ? `${REST_API_PREFIX}/projects?${query}`
      : REST_API_PREFIX + '/projects'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch projects');
  }
  const projects: Project[] = await response.json();
  return projects.map((project) => ({
    ...project,
    key: project.key || project.identifier,
  }));
}

export async function syncTracker(
  trackerId: string
): Promise<{ status: string }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/trackers/${trackerId}/sync`,
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    let detail = 'Failed to queue tracker sync';
    try {
      const body = await response.json();
      detail =
        (typeof body.detail === 'string' && body.detail) ||
        body.message ||
        detail;
    } catch {
      detail = `${detail} (${response.status})`;
    }
    throw new Error(detail);
  }
  return response.json();
}

export async function getEmbeddingsForProjects(
  projectIds: string[]
): Promise<{ data: any[] } | null> {
  const params = new URLSearchParams();
  if (projectIds.length > 0) {
    params.append('project_ids', projectIds.join(','));
  }

  const queryString = params.toString();
  const url = queryString
    ? `${REST_API_PREFIX}/embeddings?${queryString}`
    : REST_API_PREFIX + '/embeddings';

  try {
    const response = await fetchWithAuth(url);
    if (!response.ok) {
      console.error('Failed to fetch embeddings:', response.statusText);
      throw new Error('Failed to fetch embeddings for projects');
    }
    return await response.json();
  } catch (error) {
    console.error('Error in getEmbeddingsForProjects:', error);
    return null;
  }
}

export async function listOrganizations(): Promise<Organization[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/organizations');
  if (!response.ok) {
    throw new Error('Failed to fetch organizations');
  }
  const data: any = await response.json();
  return (data.items || []).map((org: Organization) => ({
    ...org,
    key: org.key || org.identifier,
    identifier: org.identifier || org.key,
  }));
}

export async function listIssueDuplicates(
  options: {
    limit?: number;
    skip?: number;
    project_ids?: string[];
    similarity_threshold?: number;
    status?: 'opened' | 'closed' | 'all';
    resolution?: 'resolved' | 'unresolved' | 'all';
  } = {}
): Promise<DuplicatesResponse> {
  const {
    limit = 10,
    skip = 0,
    project_ids = [],
    status = 'opened',
    similarity_threshold = DEFAULT_SIMILARITY_THRESHOLD,
    resolution = 'all',
  } = options;

  const params = new URLSearchParams({
    limit: limit.toString(),
    skip: skip.toString(),
  });
  project_ids.forEach((id) => params.append('project_ids', id));
  params.append('status', status);
  params.append('similarity_threshold', similarity_threshold.toString());
  if (resolution && resolution !== 'all') {
    params.append('resolution', resolution);
  }

  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issue-duplicates?${params.toString()}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch duplicate issues');
  }
  return response.json();
}

export type VerdictErrorCode = 'no_default_ai_model' | 'timeout' | 'failed';

export class VerdictError extends Error {
  code: VerdictErrorCode;
  status: number;

  constructor(code: VerdictErrorCode, status: number, message?: string) {
    super(message ?? code);
    this.name = 'VerdictError';
    this.code = code;
    this.status = status;
  }
}

function verdictErrorFromBody(status: number, body: unknown): VerdictError {
  const detail =
    body && typeof body === 'object' && 'detail' in body
      ? (body as { detail: unknown }).detail
      : undefined;
  if (
    detail &&
    typeof detail === 'object' &&
    'code' in detail &&
    (detail as { code: unknown }).code === 'no_default_ai_model'
  ) {
    return new VerdictError('no_default_ai_model', status);
  }
  return new VerdictError('failed', status);
}

export type VerdictBatchState =
  'done' | 'pending' | 'failed' | 'no_model' | 'not_found';

export interface VerdictBatchItem {
  issue1_id: string;
  issue2_id: string;
  state: VerdictBatchState;
  verdict?: {
    decision?: string;
    reason?: string;
    suggestion?: string;
    resolution?: string;
  } | null;
  error_code?: string | null;
}

export interface VerdictBatchResponse {
  items: VerdictBatchItem[];
  pending: number;
}

/**
 * Verdicts for a page of pairs in one call (#1588 successor). Stored verdicts
 * come back at once; new pairs come back `pending` while the server checks
 * them in the background, so callers ask again for those.
 */
export async function getAIVerdicts(
  pairs: { issue1_id: string; issue2_id: string }[],
  options: { retry?: boolean } = {}
): Promise<VerdictBatchResponse> {
  let response: Response;
  try {
    response = await fetchWithTimeout(
      REST_API_PREFIX + '/issue-duplicates/verdicts',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pairs, retry: options.retry ?? false }),
      },
      15000
    );
  } catch (error) {
    if (error instanceof Error && error.name === 'TimeoutError') {
      throw new VerdictError('timeout', 0);
    }
    throw error;
  }
  if (!response.ok) {
    let body: unknown = null;
    try {
      body = await response.json();
    } catch {
      body = null;
    }
    throw verdictErrorFromBody(response.status, body);
  }
  return response.json();
}

export async function getProjectDuplicateStats(options: {
  project_ids?: string[];
  status?: 'opened' | 'closed' | 'all';
  similarity_threshold?: number;
}): Promise<any> {
  const {
    project_ids = [],
    status = 'opened',
    similarity_threshold = DEFAULT_SIMILARITY_THRESHOLD,
  } = options;
  const params = new URLSearchParams();
  project_ids.forEach((id) => params.append('project_ids', id));
  params.append('status', status);
  params.append('similarity_threshold', similarity_threshold.toString());
  const url = `${REST_API_PREFIX}/project-duplicate-stats?${params.toString()}`;
  const response = await fetchWithAuth(url);
  if (!response.ok) {
    throw new Error('Failed to fetch project duplicate stats');
  }
  return response.json();
}

export async function dismissDuplicatePair(
  issue1Id: string,
  issue2Id: string
): Promise<{ success: boolean }> {
  // Simulate network delay
  await new Promise((resolve) => setTimeout(resolve, 500));

  // In a real implementation, you would make a call to your backend here
  // to record the dismissal.

  return Promise.resolve({ success: true });
}

export async function getResolutionSuggestion(
  issue1_id: string,
  issue2_id: string,
  resolution: 'merged' | 'deconflicted'
): Promise<any> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/ai-suggestion', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ issue1_id, issue2_id, resolution }),
  });

  if (!response.ok) {
    throw new Error('Failed to get resolution suggestion');
  }

  return response.json();
}

export async function executeIssueDuplicateResolution(
  resolutionData: any
): Promise<any> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue-duplicates/execute-resolution',
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(resolutionData),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(
        errorData,
        'Failed to execute issue duplicate resolution'
      )
    );
  }
  return response.json();
}

export async function getIssueCompliance(
  issueId: string,
  promptName: string
): Promise<IssueComplianceResult> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issue_compliance/${issueId}?prompt_name=${promptName}`,
    {
      method: 'GET',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch issue compliance');
  }
  return response.json();
}

/**
 * Stored compliance results for a page of issues in one request. Never
 * triggers model calls; unscored issues are simply absent from the map.
 */
export async function getIssueComplianceBatch(
  issueIds: string[],
  promptName: string
): Promise<Record<string, IssueComplianceResult>> {
  if (issueIds.length === 0) return {};
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue_compliance/batch',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ issue_ids: issueIds, prompt_name: promptName }),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch issue compliance');
  }
  const data = await response.json();
  return data?.results ?? {};
}

export async function getComplianceImprovementSuggestion(
  issueId: string,
  promptName: string
): Promise<ComplianceSuggestion> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issue_compliance_suggestion/${issueId}?prompt_name=${promptName}`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(
        errorData,
        'Failed to get compliance improvement suggestion'
      )
    );
  }
  return response.json();
}

export async function proposeResolution(resolutionData: any) {
  return await fetchWithAuth(
    REST_API_PREFIX + '/issue-duplicates/propose-resolution',
    {
      method: 'PATCH',
      body: JSON.stringify(resolutionData),
    }
  );
}

export async function updateIssueContent(
  issueId: string,
  title: string,
  description: string,
  changes: string
): Promise<Issue> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/issue_compliance_update/${issueId}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, description, changes }),
    }
  );

  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update issue content')
    );
  }

  return response.json();
}

export async function getCompliancePrompts(): Promise<
  CompliancePromptMetadata[]
> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/issue_compliance_prompts'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch compliance prompts');
  }
  return response.json();
}

// Billing
export async function fetchPlans() {
  const response = await fetchWithAuth(REST_API_PREFIX + '/billing/plans');
  if (!response.ok) {
    throw new Error('Failed to fetch plans');
  }
  return response.json();
}

export async function getCurrentSubscription() {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/billing/subscription'
  );
  if (!response.ok) {
    if (response.status === 404) {
      return null; // No subscription found
    }
    throw new Error('Failed to fetch subscription');
  }
  return response.json();
}

// Tools API
export interface ToolSummary {
  read_only_hint?: boolean;
  free_form_code?: boolean;
  inspection_profile?: 'cloudflare' | 'fetch' | 'unsupported' | null;
  name: string;
  description: string;
  source: 'builtin' | 'mcp' | 'agent';
  source_id: string | null;
  upstream_name?: string | null;
  missing_tool?: boolean;
  source_name: string;
  is_enabled: boolean;
  requires_tracker: boolean;
  required_tracker_types: string[];
  is_supported: boolean;
  unsupported_reason: string | null;
  approval_workflow_id: string | null;
  config_id: string | null;
  has_approval_condition: boolean;
  caller_rules?: AccessRule[];
  access_rules: Omit<AccessRule, 'account_id' | 'tool_configuration_id'>[];
  justification_mode: string | null;
  enabled_for_agents: string[];
  schema_tokens_estimate: number;
  adapters: string[];
  has_condition: boolean;
  /** MCP tool hidden from agents: an older server owns the same name. */
  shadowed?: boolean;
  warnings?: string[];
}

/** List metadata and policy state; input definitions stay on the full route. */
export async function getToolsSummary(
  cache?: RequestCache
): Promise<ToolSummary[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/tools/summary', {
    cache,
  });
  if (!response.ok) {
    throw new ApiError('Failed to fetch tool summaries', response.status);
  }
  return response.json();
}

/** One server page of tool summaries. */
export interface ToolSummaryPage {
  items: ToolSummary[];
  /** Tools matching the filters on every page, or null if not sent. */
  total: number | null;
}

/** Read one page of tools, filtered and searched by the server. */
export async function getToolsSummaryPage(params: {
  limit: number;
  offset: number;
  search?: string;
  sources?: ToolSummary['source'][];
  signal?: AbortSignal;
}): Promise<ToolSummaryPage> {
  const query = new URLSearchParams({
    limit: String(params.limit),
    offset: String(params.offset),
  });
  if (params.search) query.set('q', params.search);
  for (const source of params.sources ?? []) query.append('source', source);
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tools/summary?${query}`,
    { signal: params.signal }
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch tool summaries', response.status);
  }
  const items: ToolSummary[] = await response.json();
  const header = response.headers.get('X-Total-Count');
  const total = header === null ? NaN : Number(header);
  return { items, total: Number.isFinite(total) ? total : null };
}

/** One tool's identity and policy state, as the Policies page needs it. */
export interface ToolRuleIndexRow {
  free_form_code?: boolean;
  inspection_profile?: 'cloudflare' | 'fetch' | 'unsupported' | null;
  shadowed?: boolean;
  name: string;
  source: 'builtin' | 'mcp' | 'agent';
  source_id: string | null;
  upstream_name?: string | null;
  managed_agent_name?: string | null;
  missing_tool?: boolean;
  source_name: string;
  is_enabled: boolean;
  approval_workflow_id: string | null;
  config_id: string | null;
  has_approval_condition: boolean;
  access_rules: AccessRule[];
  caller_rules?: AccessRule[];
}

/**
 * The rules index behind Policies: every tool without descriptions or input
 * schemas, a fraction of the full `/tools` catalogue (#1695).
 */
export async function getToolRules(
  signal?: AbortSignal
): Promise<ToolRuleIndexRow[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/tools/rules', {
    signal,
  });
  if (!response.ok) {
    throw new Error('Failed to fetch tool rules');
  }
  return response.json();
}

export async function getTools(): Promise<any[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/tools');
  if (!response.ok) {
    throw new Error('Failed to fetch tools');
  }
  return response.json();
}

export async function createToolConfiguration(
  config: any,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<any> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/tool-configurations',
    {
      retryAuth: request.retryAuth,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to create tool configuration')
    );
  }
  return response.json();
}

export async function getToolConfiguration(configId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch tool configuration');
  }
  return response.json();
}

export async function updateToolConfiguration(
  configId: string,
  config: any
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(config),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update tool configuration')
    );
  }
  return response.json();
}

export async function deleteToolConfiguration(configId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to delete tool configuration');
  }
}

// Tool Approval Condition API
export async function getToolApprovalCondition(configId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}/approval-condition`
  );
  if (!response.ok) {
    // 404 is expected if no condition exists yet
    if (response.status === 404) {
      return null;
    }
    throw new Error('Failed to fetch tool approval condition');
  }
  return response.json();
}

export async function updateToolApprovalCondition(
  configId: string,
  condition: string | null
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}/condition`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approval_condition: condition }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update tool approval condition')
    );
  }
  return response.json();
}

// Access Rules API
export type ApprovalBehavior = 'every_call' | 'attended_only';
export interface AccessRule {
  caller?: import('./utils/rule-journey').CallerScope;
  rule_revision?: string;
  proposal_only?: boolean;
  member_decides?: boolean;
  approval_behavior?: ApprovalBehavior | null;
  id: string;
  account_id: string;
  tool_configuration_id: string;
  action: 'allow' | 'deny' | 'require_approval';
  condition_expression: string | null;
  condition_type: 'simple' | 'cel';
  priority: number;
  description: string | null;
  is_enabled: boolean;
  approval_workflow_id: string | null;
}

export interface AccessRuleCreate {
  approval_behavior?: ApprovalBehavior | null;
  action: 'allow' | 'deny' | 'require_approval';
  condition_expression?: string | null;
  condition_type?: 'simple' | 'cel';
  before_approval_rule_id?: string;
  before_rule_action?: AccessRule['action'];
  priority?: number | null;
  description?: string | null;
  is_enabled?: boolean;
  approval_workflow_id?: string | null;
}

export interface AccessRuleUpdate {
  approval_behavior?: ApprovalBehavior | null;
  action?: 'allow' | 'deny' | 'require_approval';
  condition_expression?: string | null;
  condition_type?: 'simple' | 'cel';
  priority?: number;
  description?: string | null;
  is_enabled?: boolean;
  approval_workflow_id?: string | null;
}

/** Persist an entire reviewed tool-rule order in one transaction. */
export async function reorderAccessRules(
  configId: string,
  previous: string[],
  ordered: string[]
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}/access-rules/order`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ previous, ordered }),
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok)
    throw new Error(
      extractErrorMessage(
        await response.json().catch(() => ({})),
        'Could not reorder rules.'
      )
    );
}

export async function listAccessRules(configId: string): Promise<AccessRule[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}/access-rules`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch access rules');
  }
  return response.json();
}

export class DuplicateAccessRuleError extends Error {
  constructor(
    message: string,
    readonly ruleId: string
  ) {
    super(message);
  }

  get href(): string {
    return `/console/policies?rule=${encodeURIComponent(this.ruleId)}`;
  }
}

async function accessRuleError(
  response: Response,
  fallback: string
): Promise<Error> {
  const data = await response.json().catch(() => ({}));
  const message = extractErrorMessage(data, fallback);
  if (
    response.status === 409 &&
    data.detail?.code === 'duplicate_access_rule' &&
    typeof data.detail.rule_id === 'string'
  ) {
    return new DuplicateAccessRuleError(message, data.detail.rule_id);
  }
  return new Error(message);
}

export async function createAccessRule(
  configId: string,
  rule: AccessRuleCreate,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<AccessRule> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tool-configurations/${configId}/access-rules`,
    {
      retryAuth: request.retryAuth,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rule),
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    throw await accessRuleError(response, 'Failed to create access rule');
  }
  return response.json();
}

export async function updateAccessRule(
  ruleId: string,
  rule: AccessRuleUpdate,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<AccessRule> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/access-rules/${ruleId}`,
    {
      retryAuth: request.retryAuth,
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rule),
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    throw await accessRuleError(response, 'Failed to update access rule');
  }
  return response.json();
}

export async function deleteAccessRule(
  ruleId: string,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/access-rules/${ruleId}`,
    {
      retryAuth: request.retryAuth,
      method: 'DELETE',
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    throw new Error('Failed to delete access rule');
  }
}

export interface ModelIOCondition {
  expression: string;
  /** `notify` is model I/O only: record and tell policy owners, never block. */
  action: 'allow' | 'deny' | 'require_approval' | 'notify' | 'redact';
  condition_type?: 'simple' | 'cel';
  description?: string | null;
}

export interface ModelIODetectors {
  pii?: boolean | { types?: string[] };
  injection?: boolean;
  moderation?: boolean | { backend?: string };
  /** Run a configured classifier (#2760); model.request rules. */
  classifier?: { name: string };
}

export interface ModelIORule {
  id: string;
  target: 'model.request' | 'model.response';
  enabled?: boolean;
  description?: string | null;
  approval_workflow?: string | null;
  detectors?: ModelIODetectors | null;
  detector_timeout_ms?: number;
  on_detector_timeout?: 'allow' | 'deny';
  /** model.request redact rules: also rewrite the request sent upstream. */
  redact_upstream?: boolean;
  conditions: ModelIOCondition[];
}

export interface SensitiveDataTypeInfo {
  id: string;
  label: string;
  description: string;
  example: string;
  locales: string[];
  checksum: boolean;
  builtin: boolean;
}

export interface SensitiveDataTypesResponse {
  types: SensitiveDataTypeInfo[];
  default_types: string[];
}

export interface SensitiveDataTestMatch {
  type: string;
  start: number;
  end: number;
  confidence: number;
}

export interface SensitiveDataTestResponse {
  matches: SensitiveDataTestMatch[];
  types_found: string[];
  count: number;
  redacted_preview?: string | null;
}

export async function getSensitiveDataTypes(): Promise<SensitiveDataTypesResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/policies/sensitive-data/types'
  );
  if (!response.ok) {
    throw new Error('Failed to load sensitive data types');
  }
  return response.json();
}

/** Run the detectors on sample text. The server neither logs nor stores it. */
export async function testSensitiveData(body: {
  text: string;
  types?: string[];
  config?: Record<string, unknown>;
}): Promise<SensitiveDataTestResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/policies/sensitive-data/test',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to test sensitive data detectors')
    );
  }
  return response.json();
}

/** Verdict from `POST /policies/classifiers/{name}/test` (#2760 §10). */
export interface ClassifierTestResponse {
  classifier: string;
  model: string;
  threshold: number;
  max_chunk_chars: number;
  verdict: 'sensitive' | 'clean' | null;
  category: string | null;
  confidence: number | null;
  flagged: boolean;
  /** Reason code when there is no verdict (timeout, model_not_local, ...). */
  unavailable: string | null;
  latency_ms: number | null;
  calls: number;
}

/** Classify sample text with a configured classifier. Not stored or cached. */
export async function testClassifier(
  name: string,
  text: string
): Promise<ClassifierTestResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/classifiers/${encodeURIComponent(name)}/test`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to test classifier')
    );
  }
  return response.json();
}

export interface ClassifierStatusEntry {
  name: string;
  model: string;
  /** The model alias resolves to a local model. */
  local: boolean;
  /** disabled, model_missing or model_not_local; null when usable. */
  problem: string | null;
  last_latency_ms: number | null;
  last_seen_at: string | null;
  blocked_unavailable_last_hour: number;
}

export interface ClassifierStatusResponse {
  enabled: boolean;
  classifiers: ClassifierStatusEntry[];
  /** Gateway aliases of local models a classifier may use. */
  local_models: string[];
}

export async function getClassifierStatus(
  options: { attention?: boolean } = {}
): Promise<ClassifierStatusResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/classifiers/status${options.attention ? '?attention=true' : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch classifier status');
  }
  return response.json();
}

export async function listModelIORules(
  signal?: AbortSignal
): Promise<ModelIORule[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/policies/model-io-rules',
    { signal }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch model I/O rules');
  }
  const data = await response.json();
  return data.rules || [];
}

export async function createModelIORule(
  rule: ModelIORule,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<ModelIORule> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/policies/model-io-rules',
    {
      retryAuth: request.retryAuth,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rule),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to save model I/O rule')
    );
  }
  return response.json();
}

export async function updateModelIORule(
  ruleId: string,
  rule: ModelIORule,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<ModelIORule> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/model-io-rules/${encodeURIComponent(ruleId)}`,
    {
      retryAuth: request.retryAuth,
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(rule),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update model I/O rule')
    );
  }
  return response.json();
}

export async function patchModelIORule(
  ruleId: string,
  patch: { enabled: boolean }
): Promise<ModelIORule> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/model-io-rules/${encodeURIComponent(ruleId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update model I/O rule')
    );
  }
  return response.json();
}

export async function deleteModelIORule(
  ruleId: string,
  request: Pick<AuthFetchOptions, 'retryAuth'> = {}
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/model-io-rules/${encodeURIComponent(ruleId)}`,
    { retryAuth: request.retryAuth, method: 'DELETE' }
  );
  if (!response.ok) {
    throw new Error('Failed to delete model I/O rule');
  }
}

// ---------------------------------------------------------------------------
// Policy versions and diffs
//
// The policy endpoints answer with wrapper objects, not bare arrays, and the
// version counts sit flat on each row. The console renders lists and grouped
// diffs, so the shapes are converted here, once, at the boundary. A view that
// iterates a wrapper object throws "is not iterable" inside Lit's repeat()
// directive, which aborts the render and leaves every later part of the
// template (all the dialogs) uncommitted.
// ---------------------------------------------------------------------------

/** Counts shown when a policy version row is expanded. */
export interface PolicyVersionSummary {
  mcp_servers_count: number;
  tools_count: number;
  policies_count: number;
}

export interface PolicyVersion {
  id: string;
  version_number: number;
  tag: string | null;
  description: string | null;
  /** Null when the payload omits it, so the row can leave the date out. */
  created_at: string | null;
  /** UUID from PolicyVersionMetadata.created_by_user_id; null if omitted. */
  created_by_user_id: string | null;
  is_active: boolean;
  snapshot_summary: PolicyVersionSummary;
}

function asNumber(value: unknown): number {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function asNullableString(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/**
 * Accept every shape the versions endpoint has used: a bare array, the
 * current `{versions: [...], total: n}` wrapper, or a `{items: [...]}` page.
 * Always answers with an array so callers can iterate without checking.
 */
export function normalizePolicyVersions(payload: unknown): PolicyVersion[] {
  const source = payload as Record<string, unknown> | null | undefined;
  const rows = Array.isArray(payload)
    ? payload
    : Array.isArray(source?.versions)
      ? (source?.versions as unknown[])
      : Array.isArray(source?.items)
        ? (source?.items as unknown[])
        : [];

  return (
    rows
      .filter(
        (row): row is Record<string, unknown> =>
          typeof row === 'object' && row !== null
      )
      // An id is the row's key in repeat() and the path segment every version
      // action posts to. A row without one would share a key with the next such
      // row and could not be tagged, rolled back or deleted, so drop it.
      .filter(
        (row) => asNullableString(row.id) !== null || asNumber(row.id) > 0
      )
      .map((row) => {
        const summary = (row.snapshot_summary ?? {}) as Record<string, unknown>;
        return {
          id: String(row.id),
          version_number: asNumber(row.version_number),
          tag: asNullableString(row.tag),
          description: asNullableString(row.description),
          created_at: asNullableString(row.created_at),
          created_by_user_id: asNullableString(row.created_by_user_id),
          is_active: Boolean(row.is_active),
          snapshot_summary: {
            mcp_servers_count: asNumber(
              summary.mcp_servers_count ?? row.mcp_servers_count
            ),
            tools_count: asNumber(summary.tools_count ?? row.tools_count),
            policies_count: asNumber(
              summary.policies_count ?? row.policies_count
            ),
          },
        };
      })
  );
}

export async function listPolicyVersions(limit = 50): Promise<PolicyVersion[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/policies/versions?limit=${limit}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch versions');
  }
  return normalizePolicyVersions(await response.json());
}

export interface PolicyDiffChange {
  type: 'added' | 'removed' | 'modified';
  category: string;
  name: string;
  details?: string;
}

export interface PolicyDiffResult {
  warnings?: string[];
  summary: string;
  has_changes: boolean;
  changes: {
    added: PolicyDiffChange[];
    removed: PolicyDiffChange[];
    modified: PolicyDiffChange[];
  };
}

/** Section labels for the JSON paths the diff endpoint reports. */
const POLICY_DIFF_CATEGORIES: Record<string, string> = {
  mcp_servers: 'MCP server',
  approval_workflows: 'Approval route',
  tools: 'Tool',
  model_io: 'Model I/O rule',
  metadata: 'Metadata',
  defaults: 'Defaults',
};

/** `tools` becomes `Tool`; an unknown section keeps its own spelling. */
function describeDiffCategory(section: string): string {
  return POLICY_DIFF_CATEGORIES[section] ?? section;
}

/** `$.tools[name=shell]` becomes `{ category: 'Tool', name: 'shell' }`. */
function describeDiffPath(path: string): { category: string; name: string } {
  const cleaned = path.replace(/^\$\.?/, '');
  // Greedy up to the last bracket: a tool named `read[all]` is legal and its
  // name must not be cut short or fall through to the category.
  const match = cleaned.match(/^([^[]+)\[(?:name|id)=(.*)\]$/);
  if (match) {
    return { category: describeDiffCategory(match[1]), name: match[2] };
  }
  const bracket = cleaned.indexOf('[');
  if (bracket > 0) {
    // A selector this function does not understand: show it as the name so
    // the operator reads a section label they recognise.
    return {
      category: describeDiffCategory(cleaned.slice(0, bracket)),
      name: cleaned.slice(bracket + 1).replace(/\]$/, ''),
    };
  }
  return { category: describeDiffCategory(cleaned), name: '' };
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** One line of a value, short enough to sit under a diff row. */
function summarizeDiffValue(value: unknown): string {
  if (value === null || value === undefined) {
    return 'unset';
  }
  if (typeof value === 'string') {
    if (value === '') {
      return 'empty';
    }
    return value.length > 60 ? `${value.slice(0, 57)}...` : value;
  }
  return String(value);
}

function isScalar(value: unknown): boolean {
  return (
    value === null ||
    value === undefined ||
    typeof value === 'string' ||
    typeof value === 'number' ||
    typeof value === 'boolean'
  );
}

/**
 * Say what a `modify` entry actually changed. The endpoint sends `old_value`
 * and `new_value` (whole objects for a named item, a scalar for a leaf), so
 * name the changed keys, or the before and after when there is only one.
 */
export function describeDiffChange(
  oldValue: unknown,
  newValue: unknown
): string | undefined {
  if (isScalar(oldValue) && isScalar(newValue)) {
    if (oldValue === newValue) {
      return undefined;
    }
    return `was ${summarizeDiffValue(oldValue)}, now ${summarizeDiffValue(newValue)}`;
  }
  if (!isPlainObject(oldValue) || !isPlainObject(newValue)) {
    return undefined;
  }
  const keys = Array.from(
    new Set([...Object.keys(oldValue), ...Object.keys(newValue)])
  )
    .filter(
      (key) => JSON.stringify(oldValue[key]) !== JSON.stringify(newValue[key])
    )
    .sort();
  if (keys.length === 0) {
    return undefined;
  }
  if (keys.length === 1) {
    const key = keys[0];
    const detail = describeDiffChange(oldValue[key], newValue[key]);
    return detail ? `${key}: ${detail}` : `changed ${key}`;
  }
  if (keys.length > 4) {
    return `changed ${keys.slice(0, 4).join(', ')} and ${keys.length - 4} more`;
  }
  return `changed ${keys.join(', ')}`;
}

function asDiffChanges(
  value: unknown,
  type: PolicyDiffChange['type']
): PolicyDiffChange[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .filter(
      (item): item is Record<string, unknown> =>
        typeof item === 'object' && item !== null
    )
    .map((item) => ({
      type,
      // Older payloads carry the raw section name, so label it the same way
      // the flat branch labels a path: one spelling in the dialog either way.
      category: describeDiffCategory(String(item.category ?? '')),
      name: String(item.name ?? ''),
      details:
        typeof item.details === 'string' && item.details !== ''
          ? item.details
          : undefined,
    }));
}

/**
 * The diff endpoint answers with a flat `changes` list of
 * `{path, operation, ...}` items; the dialog renders added, removed, and
 * modified sections. Group the list here, and pass an already grouped object
 * through unchanged so older payloads still render.
 */
export function normalizePolicyDiff(payload: unknown): PolicyDiffResult | null {
  if (typeof payload !== 'object' || payload === null) {
    return null;
  }
  const source = payload as Record<string, unknown>;
  const grouped: PolicyDiffResult['changes'] = {
    added: [],
    removed: [],
    modified: [],
  };

  if (Array.isArray(source.changes)) {
    for (const item of source.changes) {
      if (typeof item !== 'object' || item === null) {
        continue;
      }
      const entry = item as Record<string, unknown>;
      const operation = String(entry.operation ?? entry.type ?? '');
      const bucket =
        operation === 'add' || operation === 'added'
          ? 'added'
          : operation === 'remove' || operation === 'removed'
            ? 'removed'
            : 'modified';
      const described = describeDiffPath(String(entry.path ?? ''));
      const details =
        typeof entry.details === 'string' && entry.details !== ''
          ? entry.details
          : bucket === 'modified'
            ? describeDiffChange(entry.old_value, entry.new_value)
            : undefined;
      grouped[bucket].push({
        type: bucket,
        category:
          entry.category !== undefined && entry.category !== null
            ? describeDiffCategory(String(entry.category))
            : described.category,
        name: String(entry.name ?? described.name),
        details,
      });
    }
  } else if (typeof source.changes === 'object' && source.changes !== null) {
    const changes = source.changes as Record<string, unknown>;
    grouped.added = asDiffChanges(changes.added, 'added');
    grouped.removed = asDiffChanges(changes.removed, 'removed');
    grouped.modified = asDiffChanges(changes.modified, 'modified');
  }

  const count =
    grouped.added.length + grouped.removed.length + grouped.modified.length;
  return {
    summary: typeof source.summary === 'string' ? source.summary : '',
    warnings: Array.isArray(source.warnings)
      ? source.warnings.filter(
          (item): item is string => typeof item === 'string'
        )
      : [],
    // The server's own verdict wins: it knows about changes the console does
    // not render (defaults, metadata) and about an empty but valid diff.
    has_changes:
      typeof source.has_changes === 'boolean' ? source.has_changes : count > 0,
    changes: grouped,
  };
}

export interface PolicyRollbackResult {
  success: boolean;
  error: string | null;
  changes: PolicyDiffResult | null;
}

/**
 * The rollback endpoint answers with `{success, diff, error}`. The dialog
 * reads a grouped diff under `changes`, so map both spellings.
 */
export function normalizePolicyRollback(
  payload: unknown
): PolicyRollbackResult {
  const source = (payload ?? {}) as Record<string, unknown>;
  const rawDiff = source.changes ?? source.diff ?? null;
  return {
    success: Boolean(source.success),
    error: asNullableString(source.error),
    changes: normalizePolicyDiff(rawDiff),
  };
}

// Approval Routes API
/** The routes people made, without the ones made for one owner question. */
export const APPROVAL_ROUTES_PATH = '/approval-routes?include_generated=false';

export async function getApprovalWorkflows(
  cache?: RequestCache,
  signal?: AbortSignal
): Promise<any[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + APPROVAL_ROUTES_PATH, {
    cache,
    signal,
  });
  if (!response.ok) {
    throw new Error('Failed to fetch approval routes');
  }
  return response.json();
}

export async function createApprovalWorkflow(workflow: any): Promise<any> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/approval-routes', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(workflow),
  });
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to create approval route')
    );
  }
  return response.json();
}

export async function getApprovalWorkflow(workflowId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-routes/${workflowId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch approval route');
  }
  return response.json();
}

export async function updateApprovalWorkflow(
  workflowId: string,
  workflow: any
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-routes/${workflowId}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(workflow),
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to update approval route')
    );
  }
  return response.json();
}

export async function deleteApprovalWorkflow(
  workflowId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-routes/${workflowId}`,
    {
      method: 'DELETE',
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    throw new Error('Failed to delete approval route');
  }
}

// MCP Servers API
export async function getMCPServers(
  options?: Pick<AuthFetchOptions, 'cache' | 'signal' | 'passive'>
): Promise<any[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/mcp-servers',
    options
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch MCP servers', response.status);
  }
  return response.json();
}

/** The operator blocks this address. The message is written for the person. */
export class InternalAddressError extends Error {}

function mcpServerError(errorData: any, fallback: string): Error {
  const message = extractErrorMessage(errorData, fallback);
  return errorData?.detail?.code === INTERNAL_ADDRESS
    ? new InternalAddressError(message)
    : new Error(message);
}

export async function createMCPServer(
  server: any,
  isCurrent?: () => boolean
): Promise<any> {
  // A person is looking at the form, so a blocked address is refused, not saved.
  const path = REST_API_PREFIX + '/mcp-servers?refuse_internal=true';
  const response = await fetchWithAuth(path, {
    method: 'POST',
    noReplay: true,
    retryAuth: false,
    redirect: 'error',
    isCurrent,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(server),
  });
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw mcpServerError(errorData, 'Failed to create MCP server');
  }
  return response.json();
}

export async function getMCPServer(
  serverId: string,
  isCurrent?: () => boolean
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${serverId}`,
    { cache: 'no-store', isCurrent }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch MCP server');
  }
  return response.json();
}

/** A reviewed write cannot be retried on the ordinary endpoint. */
export class ConnectionReviewUnavailable extends Error {}

export async function updateMCPServer(
  serverId: string,
  server: any,
  isCurrent?: () => boolean,
  impact?: { revision: string; signal: AbortSignal }
): Promise<any> {
  if (impact && (!impact.revision || !server.expected_grant_revision))
    throw new ConnectionReviewUnavailable();
  const reviewed =
    'expected_grant_revision' in server ||
    'expected_connection_review' in server;
  const query = impact
    ? '?impact_revision=' + encodeURIComponent(impact.revision)
    : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${serverId}${reviewed ? '/reviewed' : ''}${query}`,
    {
      method: 'PUT',
      signal: impact?.signal,
      noReplay: true,
      retryAuth: false,
      redirect: 'error',
      isCurrent,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(server),
    }
  );
  if (reviewed && [404, 405, 409].includes(response.status))
    throw new ConnectionReviewUnavailable();
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw mcpServerError(errorData, 'Failed to update MCP server');
  }
  return response.json();
}

export async function deleteMCPServer(serverId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${serverId}`,
    {
      method: 'DELETE',
      noReplay: true,
      redirect: 'error',
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    throw new Error('Failed to delete MCP server');
  }
}

export async function scanMCPServer(serverId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${serverId}/scan`,
    {
      method: 'POST',
      noReplay: true,
      redirect: 'error',
    }
  );
  if (response.status === 403)
    throw await permissionErrorFromResponse(response);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to scan MCP server')
    );
  }
  return response.json();
}

export interface ConnectedMcpClient {
  scoped_rules?:
    | {
        id: string;
        tool: string;
        action: string;
        condition: string;
        enabled: boolean;
      }[]
    | null;
  tool_set_name?: string | null;
  tool_set_id?: string | null;
  /** Sets that apply through the member or their teams. */
  inherited_tool_sets?: { source: string; label: string; name: string }[];
  client_id: string;
  client_name: string | null;
  user_id: string;
  user_name: string;
  first_use: string | null;
  last_use: string | null;
  tool_calls: number;
}

export async function listConnectedMcpClients(): Promise<ConnectedMcpClient[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/connected-mcp-clients`
  );
  if (!response.ok) throw new Error('Could not load connected clients.');
  return response.json();
}

export async function revokeMcpClient(
  client: ConnectedMcpClient
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/connected-mcp-clients/${encodeURIComponent(client.user_id)}/${encodeURIComponent(client.client_id)}`,
    { method: 'DELETE' }
  );
  if (!response.ok) throw new Error('Could not revoke the client.');
}

export async function getMCPServerTools(serverId: string): Promise<any[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${serverId}/tools`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch MCP server tools');
  }
  return response.json();
}

// Tools API - Get all available tools (built-in and external)
// Approval Requests API
export async function getApprovalRequest(requestId: string): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-requests/${requestId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch approval request');
  }
  return response.json();
}

/**
 * List approval requests for the current account.
 *
 * `runtime_session_id` scopes the list to one agent conversation, which is what
 * a live session view needs. It is ANDed with the account server-side; a
 * session belonging to another account simply returns no rows.
 */
export async function listApprovalRequests(params?: {
  status?: string;
  execution_id?: string;
  runtime_session_id?: string;
  /** Leave out requests the signed-in user already voted on. */
  awaiting_me?: boolean;
  inbox?: boolean;
  uncollected_human_items?: boolean;
  limit?: number;
  skip?: number;
}): Promise<any[]> {
  const queryParams = new URLSearchParams();
  if (params?.status) queryParams.append('status', params.status);
  if (params?.uncollected_human_items)
    queryParams.append('uncollected_human_items', 'true');
  if (params?.inbox) queryParams.append('inbox', 'true');
  if (params?.awaiting_me) queryParams.append('awaiting_me', 'true');
  if (params?.execution_id)
    queryParams.append('execution_id', params.execution_id);
  if (params?.runtime_session_id)
    queryParams.append('runtime_session_id', params.runtime_session_id);
  if (params?.limit) queryParams.append('limit', params.limit.toString());
  if (params?.skip) queryParams.append('skip', params.skip.toString());

  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-requests?${queryParams.toString()}`
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch approval requests', response.status);
  }
  return response.json();
}

/**
 * Build the JSON body for an approve/decline decision.
 *
 * Accepts either a bare comment string (legacy call sites) or an options object
 * that can also carry a question answer (`selected_option` / `answer_text`).
 * Answer fields are only serialized when present so older backends keep seeing
 * the exact payload they saw before.
 */
export function buildApprovalDecisionBody(
  approved: boolean,
  commentOrOptions?: string | ApprovalDecisionOptions | null
): Record<string, unknown> {
  const options: ApprovalDecisionOptions =
    typeof commentOrOptions === 'string' || commentOrOptions == null
      ? { comment: commentOrOptions ?? null }
      : commentOrOptions;

  const body: Record<string, unknown> = {
    approved,
    comment: options.comment || null,
  };
  if (options.selected_option != null && options.selected_option !== '') {
    body.selected_option = options.selected_option;
  }
  if (options.answer_text != null && options.answer_text !== '') {
    body.answer_text = options.answer_text;
  }
  if (approved && options.scope) body.scope = options.scope;
  // The filled-in form. Sent only when there is one, so a plain approve keeps
  // producing byte-for-byte the payload older backends already accept.
  if (options.answer != null) {
    body.answer = options.answer;
  }
  if (approved && options.arguments_version != null) {
    body.arguments_version = options.arguments_version;
  }
  if (approved && options.edited_arguments) {
    body.edited_arguments = options.edited_arguments;
  }
  if (approved && options.removed_arguments?.length) {
    body.removed_arguments = options.removed_arguments;
  }
  // Only a way the person picked. The default is the server's to choose.
  if (options.continue_with) {
    body.continue_with = {
      action: options.continue_with.action,
      session_id: options.continue_with.session_id ?? null,
    };
  }
  return body;
}

// Refresh a waiting total even when the live connection is unavailable.
export const APPROVAL_DECIDED = 'preloop-approval-decided';

/** The browser finishes a small request even when the page goes away. */
const OUTLIVES_PAGE_BYTES = 30_000;

export async function approveRequest(
  requestId: string,
  commentOrOptions?: string | ApprovalDecisionOptions
): Promise<any> {
  const body = JSON.stringify(
    buildApprovalDecisionBody(true, commentOrOptions)
  );
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-requests/${requestId}/approve`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: body.length < OUTLIVES_PAGE_BYTES,
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw Object.assign(
      new Error(extractErrorMessage(errorData, 'Failed to approve request')),
      {
        status: response.status,
        detail: errorData.detail,
        // A repeat reads what the first decision did next.
        continuation: errorData.continuation ?? null,
        // Why a change was refused, and which argument it is about.
        code: errorData.code,
        argument: errorData.argument,
      }
    );
  }
  window.dispatchEvent(new Event(APPROVAL_DECIDED));
  return response.json();
}

/** The arguments of a waiting call and their types, for an approver. */
export async function getApprovalEditForm(
  requestId: string
): Promise<import('./types').ApprovalEditForm> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-requests/${encodeURIComponent(requestId)}/edit-form`
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new ApiError(
      extractErrorMessage(errorData, 'Could not load the arguments.'),
      response.status
    );
  }
  return response.json();
}

export async function declineRequest(
  requestId: string,
  commentOrOptions?: string | ApprovalDecisionOptions
): Promise<any> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-requests/${requestId}/decline`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(buildApprovalDecisionBody(false, commentOrOptions)),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw Object.assign(
      new Error(extractErrorMessage(errorData, 'Failed to decline request')),
      {
        status: response.status,
        detail: errorData.detail,
        continuation: errorData.continuation ?? null,
      }
    );
  }
  window.dispatchEvent(new Event(APPROVAL_DECIDED));
  return response.json();
}

/** What the batch endpoint reports back about one of the ids it was sent. */
export interface ApprovalBatchItemResult {
  id: string;
  ok: boolean;
  status?: string | null;
  error?: string | null;
}

export interface ApprovalBatchResponse {
  results: ApprovalBatchItemResult[];
  succeeded: number;
  failed: number;
}

/**
 * Decide several approval requests with one call.
 *
 * The batch never fails as a whole: an id that expired while the operator was
 * reading comes back as its own failed result, so the caller can name it and
 * leave the rest alone.
 */
export async function decideApprovalsBatch(
  ids: string[],
  approved: boolean,
  comment?: string,
  /** By id: the version of the arguments on screen, where it is known. */
  versions: Record<string, number | undefined> = {}
): Promise<ApprovalBatchResponse> {
  const seen = Object.entries(versions).filter(([, v]) => v !== undefined);
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/approval-requests/decide-batch',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ids,
        approved,
        comment: comment ?? null,
        ...(approved &&
          seen.length && { arguments_versions: Object.fromEntries(seen) }),
      }),
      keepalive: ids.length <= 500,
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to record the decisions')
    );
  }
  window.dispatchEvent(new Event(APPROVAL_DECIDED));
  return response.json();
}

// ============================================================================
// User Management API Functions
// ============================================================================

export async function getUsers(
  skip = 0,
  limit = 100,
  isCurrent?: () => boolean
): Promise<import('./types').UserListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users?skip=${skip}&limit=${limit}`,
    { isCurrent }
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch users', response.status);
  }
  return response.json();
}

export async function getUser(userId: string): Promise<import('./types').User> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/users/${userId}`);
  if (!response.ok) {
    throw new Error('Failed to fetch user');
  }
  return response.json();
}

async function writeMembership(
  path: string,
  method: 'POST' | 'PATCH',
  data: import('./types').UserCreate | import('./types').UserUpdate,
  signal?: AbortSignal,
  subject?: string
): Promise<Response> {
  const owner = reviewedWriteCurrent();
  const current = () => owner() && !signal?.aborted;
  const send = (payload: unknown) =>
    fetchWithAuth(REST_API_PREFIX + path, {
      method,
      signal,
      ...(signal ? { passive: true } : {}),
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
  const response = await send(data);
  if (response.status !== 402) return response;
  const detail = (
    await response
      .clone()
      .json()
      .catch(() => null)
  )?.detail;
  if (
    detail?.code !== 'seat_confirmation_required' ||
    typeof detail.message !== 'string' ||
    typeof detail.confirmation !== 'string' ||
    !current()
  )
    return response;
  const { confirmSeat } = await import('./components/seat-confirmation');
  const label =
    method === 'POST' ? 'Approve and add' : 'Approve and reactivate';
  if (
    !(await confirmSeat(
      subject || data.email || '',
      detail.message,
      current,
      label,
      signal
    )) ||
    !current()
  )
    throw new ApiError(
      'Membership change cancelled. No charge was added.',
      409
    );
  return send({ ...data, seat_confirmation: detail.confirmation });
}

export async function createUser(
  userData: import('./types').UserCreate
): Promise<import('./types').User> {
  const response = await writeMembership('/users', 'POST', userData);
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    const detail = errorData?.detail;
    const limit = response.status === 402 && memberLimitMessage(detail);
    throw new ApiError(
      limit || extractErrorMessage(errorData, 'Failed to create user'),
      response.status,
      detail?.code,
      detail
    );
  }
  return response.json();
}

export async function updateUser(
  userId: string,
  userData: import('./types').UserUpdate,
  signal?: AbortSignal,
  subject?: string
): Promise<import('./types').User> {
  const response = await writeMembership(
    `/users/${userId}`,
    'PATCH',
    userData,
    signal,
    subject || userId
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to update user'));
  }
  return response.json();
}

export async function revokeMemberSessions(userId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users/${userId}/sessions/revoke-all`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to sign member out')
    );
  }
}

export async function deactivateUser(userId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users/${userId}/deactivate`,
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to deactivate user')
    );
  }
}

// ============================================================================
// Team Management API Functions
// ============================================================================

export async function getTeams(
  skip = 0,
  limit = 100,
  isCurrent?: () => boolean
): Promise<import('./types').TeamListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams?skip=${skip}&limit=${limit}`,
    { isCurrent }
  );
  if (!response.ok) {
    throw new ApiError('Failed to fetch teams', response.status);
  }
  return response.json();
}

export async function getTeam(teamId: string): Promise<import('./types').Team> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/teams/${teamId}`);
  if (!response.ok) {
    throw new Error('Failed to fetch team');
  }
  return response.json();
}

export async function createTeam(
  teamData: import('./types').TeamCreate
): Promise<import('./types').Team> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/teams', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(teamData),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to create team'));
  }
  return response.json();
}

export async function updateTeam(
  teamId: string,
  teamData: import('./types').TeamUpdate
): Promise<import('./types').Team> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/teams/${teamId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(teamData),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to update team'));
  }
  return response.json();
}

export async function deleteTeam(teamId: string): Promise<void> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/teams/${teamId}`, {
    method: 'DELETE',
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to delete team'));
  }
}

export async function getTeamMembers(
  teamId: string
): Promise<import('./types').TeamMember[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/members`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch team members');
  }
  return response.json();
}

export async function addTeamMember(
  teamId: string,
  userId: string,
  roleId?: string
): Promise<import('./types').TeamMember> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/members`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: userId, role_id: roleId }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to add team member')
    );
  }
  return response.json();
}

export async function removeTeamMember(
  teamId: string,
  userId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/members/${userId}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to remove team member')
    );
  }
}

export async function getTeamRoles(
  teamId: string
): Promise<import('./types').Role[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/roles`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch team roles');
  }
  return response.json();
}

export async function assignTeamRole(
  teamId: string,
  roleId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/roles`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role_id: roleId }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to assign role to team')
    );
  }
}

export async function removeTeamRole(
  teamId: string,
  roleId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/teams/${teamId}/roles/${roleId}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to remove role from team')
    );
  }
}

// ============================================================================
// Invitation Management API Functions
// ============================================================================

export async function getInvitations(
  skip = 0,
  limit = 100,
  status?: 'pending' | 'accepted' | 'expired' | 'cancelled',
  isCurrent?: () => boolean
): Promise<import('./types').InvitationListResponse> {
  let url = `${REST_API_PREFIX}/invitations?skip=${skip}&limit=${limit}`;
  if (status) {
    url += `&status_filter=${status}`;
  }
  const response = await fetchWithAuth(url, { isCurrent });
  if (!response.ok) {
    throw new Error('Failed to fetch invitations');
  }
  return response.json();
}

/** Bind a review to its membership, including storage changes before events. */
export function reviewedWriteCurrent(): () => boolean {
  const epoch = sessionEpoch;
  const cache = currentConsoleSession()?.cache;
  const token = localStorage.getItem('accessToken');
  const subject = tokenSubject(token);
  return () => {
    const active = localStorage.getItem('accessToken');
    return (
      !!active &&
      epoch === sessionEpoch &&
      currentConsoleSession()?.cache === cache &&
      (!cache || !subject || cache.scope.effectivePerson === subject) &&
      (subject ? tokenSubject(active) === subject : active === token)
    );
  };
}

function matchesInvitation(
  sent: import('./types').InvitationCreate,
  receipt: import('./types').UserInvitation
): boolean {
  const scope = currentConsoleSession()?.cache.scope;
  return (
    typeof receipt?.id === 'string' &&
    !!receipt.id &&
    receipt.status === 'pending' &&
    typeof receipt.email === 'string' &&
    receipt.email.toLowerCase() === sent.email.trim().toLowerCase() &&
    typeof receipt.email_sent === 'boolean' &&
    (!scope ||
      (receipt.account_id === scope.account &&
        receipt.invited_by === scope.effectivePerson)) &&
    typeof receipt.scope_digest === 'string' &&
    !!receipt.scope_digest &&
    typeof receipt.tool_set_id === 'string' &&
    !!receipt.tool_set_id &&
    receipt.no_tools === (sent.no_tools === true) &&
    (sent.no_tools || receipt.tool_set_id === sent.tool_set_id) &&
    receipt.workflow_id === (sent.workflow_id ?? null) &&
    receipt.role_ids === (sent.role_ids?.join(',') || null) &&
    receipt.team_ids === (sent.team_ids?.join(',') || null)
  );
}

export async function createInvitation(
  invitationData: import('./types').InvitationCreate,
  options: Pick<AuthFetchOptions, 'passive' | 'isCurrent' | 'verifySession'> & {
    reviewed?: boolean;
  } = {}
): Promise<import('./types').UserInvitation> {
  // Old handlers silently discard scope fields. Never send them to that path.
  const reviewed =
    options.reviewed ||
    'tool_set_id' in invitationData ||
    'no_tools' in invitationData ||
    'workflow_id' in invitationData;
  const owner = reviewedWriteCurrent();
  const current = reviewed ? owner : undefined;
  if (current && (!current() || options.isCurrent?.() === false))
    throw new ApiError('Access changed. Review access again.', 409);
  const path = reviewed ? '/invitations/reviewed/create' : '/invitations';
  const response = await fetchWithAuth(REST_API_PREFIX + path, {
    method: 'POST',
    ...(reviewed ? { redirect: 'error' as const, noReplay: true } : {}),
    passive: options.passive,
    isCurrent: current
      ? () => current() && options.isCurrent?.() !== false
      : options.isCurrent,
    verifySession: options.verifySession,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(invitationData),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const detail = data?.detail;
    const code = detail?.code;
    if (
      response.status === 402 &&
      code === 'seat_confirmation_required' &&
      typeof detail.message === 'string' &&
      typeof detail.confirmation === 'string' &&
      !invitationData.seat_confirmation &&
      owner() &&
      options.isCurrent?.() !== false
    ) {
      const { confirmSeat } = await import('./components/seat-confirmation');
      if (
        !(await confirmSeat(
          invitationData.email,
          detail.message,
          () => owner() && options.isCurrent?.() !== false
        ))
      )
        throw new ApiError('Invitation cancelled. No charge was added.', 409);
      if (!owner() || options.isCurrent?.() === false)
        throw new ApiError('Access changed. Review access again.', 409);
      return createInvitation(
        { ...invitationData, seat_confirmation: detail.confirmation },
        options
      );
    }
    // Older servers only identified the gate and suggested the next tier.
    const teamRequired =
      response.status === 402 &&
      (detail?.required_plan === 'team' ||
        (code === 'seat_limit_reached' &&
          ['free', 'pro'].includes(detail.plan_id)) ||
        (code === 'upgrade_required' && detail.feature === 'rbac'));
    let message = extractErrorMessage(data, 'Failed to create invitation');
    if (
      reviewed &&
      (response.status === 405 ||
        (response.status === 404 && (!detail || detail === 'Not Found')))
    ) {
      message =
        'Invitations with reviewed access are unavailable here. Try again later.';
    } else if (teamRequired) {
      message = 'Inviting teammates needs the Team plan';
    } else if (
      detail &&
      typeof detail === 'object' &&
      !Array.isArray(detail) &&
      !detail.message
    ) {
      message =
        code === 'seat_limit_reached'
          ? 'No seats are available on this plan.'
          : 'The invitation was refused. Check your access and try again.';
    }
    throw new ApiError(
      message,
      response.status,
      code,
      teamRequired ? { ...detail, required_plan: 'team' } : detail
    );
  }
  const receipt = await response.json();
  if (
    current &&
    (response.status !== 201 ||
      !current() ||
      !matchesInvitation(invitationData, receipt))
  )
    throw new Error('Could not confirm the reviewed invitation.');
  return receipt;
}

export async function resendInvitation(
  invitationId: string,
  isCurrent?: () => boolean
): Promise<import('./types').InvitationEmailDelivery> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/invitations/${invitationId}/resend`,
    {
      isCurrent,
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to resend invitation')
    );
  }
  // Servers before the delivery report answered 204 with no body.
  if (response.status === 204) return { email_sent: true, email_error: null };
  return response.json();
}

/** The join link of a pending invitation; refused where email works. */
export async function getInvitationLink(
  invitationId: string
): Promise<{ url: string; expires_at: string }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/invitations/${encodeURIComponent(invitationId)}/link`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Could not get the link'));
  }
  return response.json();
}

export async function cancelInvitation(
  invitationId: string,
  isCurrent?: () => boolean
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/invitations/${invitationId}`,
    {
      isCurrent,
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Failed to cancel invitation')
    );
  }
}

// ============================================================================
// Role Management API Functions
// ============================================================================

export async function getRoles(
  isCurrent?: () => boolean,
  includePermissions = false
): Promise<import('./types').RoleListResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX +
      '/roles' +
      (includePermissions ? '?include_permissions=true' : ''),
    { isCurrent }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch roles');
  }
  return response.json();
}

export async function getUserRoles(
  userId: string,
  isCurrent?: () => boolean
): Promise<import('./types').Role[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users/${userId}/roles`,
    { isCurrent }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch user roles');
  }
  return response.json();
}

export async function assignUserRole(
  userId: string,
  roleId: string,
  isCurrent?: () => boolean
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users/${userId}/roles`,
    {
      isCurrent,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role_id: roleId }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to assign role'));
  }
}

export async function removeUserRole(
  userId: string,
  roleId: string,
  isCurrent?: () => boolean
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/users/${userId}/roles/${roleId}`,
    {
      isCurrent,
      method: 'DELETE',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to remove role'));
  }
}

// Features API
export type Edition = 'oss' | 'cloud' | 'enterprise';

export interface FeaturesResponse {
  edition: Edition;
  server_version: string;
  /** Installed product release; an edition image reports its own version. */
  product_version?: string;
  plugins: Array<{
    name: string;
    version: string;
    description: string;
  }>;
  features: {
    [key: string]: boolean | string[];
  };
}

export async function getFeatures(): Promise<FeaturesResponse> {
  const now = Date.now();
  if (featuresCache && featuresCache.expiresAt > now) {
    return featuresCache.data;
  }
  if (featuresInflight) {
    return featuresInflight;
  }

  const epoch = featuresEpoch;
  featuresInflight = (async () => {
    try {
      const overview = localStorage.getItem('accessToken')
        ? await readOverviewInput(
            REST_API_PREFIX + '/features',
            localStorage.getItem('accessToken')!
          )
        : null;
      const response =
        overview ?? (await fetchPublic(REST_API_PREFIX + '/features'));
      if (!response.ok) {
        throw new ApiError(
          'Failed to fetch features',
          response.status,
          undefined,
          undefined,
          false
        );
      }
      const data = (await response.json()) as FeaturesResponse;
      noteEdition(data?.edition);
      if (epoch === featuresEpoch) {
        featuresCache = {
          data,
          expiresAt: Date.now() + FEATURES_CACHE_TTL_MS,
        };
      }
      return data;
    } finally {
      if (epoch === featuresEpoch) {
        featuresInflight = null;
      }
    }
  })();

  return featuresInflight;
}

// Account Organization API
export interface AccountOrganization {
  id: string;
  organization_name: string | null;
  default_runner_pool?: string | null;
  hosted_minutes_remaining?: number | null;
  created_at: string;
  updated_at: string;
}

export async function getAccountOrganization(
  signal?: AbortSignal
): Promise<AccountOrganization> {
  const first = await takeBootAccount();
  if (first) return first;
  const response = await fetchWithAuth(REST_API_PREFIX + '/account/details', {
    signal,
  });
  if (!response.ok) {
    throw new Error('Failed to fetch account organization');
  }
  return response.json();
}

export async function updateAccountOrganization(
  details: Partial<AccountOrganization>
): Promise<AccountOrganization> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/account/details', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(details),
  });
  if (!response.ok) {
    throw new Error('Failed to update account organization');
  }
  return response.json();
}

// Managed Bitbucket Cloud OAuth (issue #1065). The routes are served by the
// managed-provider plugin and advertised through `features.bitbucket_cloud_oauth`.
// The console only ever handles an opaque completion handle: no code, token or
// secret reaches the browser.
export const BITBUCKET_CLOUD_OAUTH_FEATURE = 'bitbucket_cloud_oauth';
export const BITBUCKET_CONNECT_HANDLE_PARAM = 'bitbucket_connect';
export const BITBUCKET_CONNECT_TRACKER_PARAM = 'bitbucket_tracker';
export const BITBUCKET_CONNECT_ERROR_PARAM = 'bitbucket_error';

export type BitbucketConnectionState =
  | 'connected'
  | 'workspace_required'
  | 'reconnect_required'
  | 'disconnected'
  | 'unavailable'
  | 'not_managed';

export interface BitbucketConnectionActor {
  uuid?: string | null;
  display_name?: string | null;
  nickname?: string | null;
}

export interface BitbucketConnectionStatus {
  tracker_id: string;
  name: string;
  provider: string;
  managed: boolean;
  state: BitbucketConnectionState;
  consumer_configured: boolean;
  workspace?: string | null;
  repository?: string | null;
  actor?: BitbucketConnectionActor | null;
  /** Actual access-token expiry reported by the provider service (ISO). */
  expires_at?: string | null;
  rotation_version?: number | null;
  grant_status?: string | null;
  granted_scopes?: string[] | null;
  /** true: granted, false: missing, null: unknown (never claimed as tested). */
  capabilities: Record<string, boolean | null>;
  capabilities_verified: boolean;
  reconnect_reason?: string | null;
}

export interface BitbucketAuthorizationStart {
  authorization_url: string;
  transaction_id: string;
  expires_at: string;
  tracker_id?: string | null;
}

export interface BitbucketDiscovery {
  actor?: BitbucketConnectionActor | null;
  workspaces: Array<{
    slug: string;
    name?: string | null;
    uuid?: string | null;
  }>;
  repositories?: Array<{
    slug: string;
    full_name?: string | null;
    is_private?: boolean | null;
  }> | null;
}

/** Human-readable text for the sanitized error codes the callback may carry. */
export function describeBitbucketConnectError(code: string): string {
  switch (code) {
    case 'access_denied':
      return 'Bitbucket access was declined. No connection was created.';
    case 'invalid_state':
      return 'The Bitbucket consent link expired or was already used. Start again.';
    case 'session_mismatch':
      return 'The Bitbucket callback arrived in a different browser session. Start again from this browser.';
    case 'exchange_failed':
      return 'Bitbucket did not complete the authorization. Try again in a moment.';
    case 'not_configured':
      return 'Managed Bitbucket connections are not configured on this deployment.';
    default:
      return `Bitbucket connection failed (${code}).`;
  }
}

async function bitbucketConnectError(
  response: Response,
  fallback: string
): Promise<Error> {
  const body = await response.json().catch(() => ({}));
  const detail = body?.detail ?? body?.message;
  if (response.status === 501 || detail === 'not_configured') {
    return new Error(describeBitbucketConnectError('not_configured'));
  }
  return new Error(typeof detail === 'string' ? detail : fallback);
}

export async function startBitbucketConnect(
  returnPath?: string
): Promise<BitbucketAuthorizationStart> {
  const query = returnPath
    ? `?return_path=${encodeURIComponent(returnPath)}`
    : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/authorize${query}`,
    { credentials: 'include' }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to start the Bitbucket connection'
    );
  }
  return response.json();
}

export async function completeBitbucketConnect(body: {
  handle: string;
  name?: string;
  workspace?: string;
  repository?: string;
}): Promise<BitbucketConnectionStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/bitbucket/complete',
    {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to complete the Bitbucket connection'
    );
  }
  return response.json();
}

export async function getBitbucketConnectionStatus(
  trackerId: string
): Promise<BitbucketConnectionStatus> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/status`
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to read the Bitbucket connection status'
    );
  }
  return response.json();
}

export async function getBitbucketDiscovery(
  trackerId: string,
  workspace?: string
): Promise<BitbucketDiscovery> {
  const query = workspace ? `?workspace=${encodeURIComponent(workspace)}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/discovery${query}`
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to list accessible Bitbucket workspaces'
    );
  }
  return response.json();
}

export async function bindBitbucketRepository(
  trackerId: string,
  body: { workspace: string; repository?: string }
): Promise<BitbucketConnectionStatus> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/binding`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to select the Bitbucket workspace'
    );
  }
  return response.json();
}

export async function startBitbucketReconnect(
  trackerId: string,
  returnPath?: string
): Promise<BitbucketAuthorizationStart> {
  const query = returnPath
    ? `?return_path=${encodeURIComponent(returnPath)}`
    : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/reconnect${query}`,
    { method: 'POST', credentials: 'include' }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to start the Bitbucket reconnect'
    );
  }
  return response.json();
}

export async function completeBitbucketReconnect(
  trackerId: string,
  handle: string
): Promise<BitbucketConnectionStatus> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/reconnect/complete`,
    {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ handle }),
    }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to complete the Bitbucket reconnect'
    );
  }
  return response.json();
}

export async function disconnectBitbucket(trackerId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/bitbucket/trackers/${encodeURIComponent(trackerId)}/disconnect`,
    { method: 'POST' }
  );
  if (!response.ok) {
    throw await bitbucketConnectError(
      response,
      'Failed to disconnect the Bitbucket connection'
    );
  }
}

// Managed Jira Cloud OAuth (Atlassian OAuth 2.0 3LO, issue #1579). Served by
// the jira_oauth managed-provider plugin and advertised through
// `features.jira_cloud_oauth`. As with Bitbucket, the console only handles an
// opaque completion handle: no code, token or secret reaches the browser.
export const JIRA_CLOUD_OAUTH_FEATURE = 'jira_cloud_oauth';
export const JIRA_CONNECT_HANDLE_PARAM = 'jira_connect';
export const JIRA_CONNECT_TRACKER_PARAM = 'jira_tracker';
export const JIRA_CONNECT_ERROR_PARAM = 'jira_error';

export type JiraConnectionState =
  | 'connected'
  | 'site_required'
  | 'reconnect_required'
  | 'disconnected'
  | 'unavailable'
  | 'not_managed';

export interface JiraConnectionActor {
  account_id?: string | null;
  name?: string | null;
}

export interface JiraSite {
  /** Atlassian cloudId. */
  id: string;
  name?: string | null;
  url: string;
  scopes?: string[] | null;
}

export interface JiraConnectionStatus {
  tracker_id: string;
  name: string;
  provider: string;
  managed: boolean;
  state: JiraConnectionState;
  consumer_configured: boolean;
  cloud_id?: string | null;
  site_url?: string | null;
  site_name?: string | null;
  actor?: JiraConnectionActor | null;
  /** Actual access-token expiry reported by the provider service (ISO). */
  expires_at?: string | null;
  rotation_version?: number | null;
  granted_scopes?: string[] | null;
  reconnect_reason?: string | null;
}

/** Human-readable text for the sanitized error codes the callback may carry. */
export function describeJiraConnectError(code: string): string {
  switch (code) {
    case 'access_denied':
      return 'Jira access was declined. No connection was created.';
    case 'invalid_state':
      return 'The Jira consent link expired or was already used. Start again.';
    case 'session_mismatch':
      return 'The Jira callback arrived in a different browser session. Start again from this browser.';
    case 'exchange_failed':
      return 'Atlassian did not complete the authorization. Try again in a moment.';
    case 'no_sites':
      return 'The Atlassian account did not grant access to any Jira site.';
    case 'not_configured':
      return 'Managed Jira connections are not configured on this deployment.';
    default:
      return `Jira connection failed (${code}).`;
  }
}

async function jiraConnectRequest<T>(
  path: string,
  fallback: string,
  init?: RequestInit
): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/jira${path}`,
    init
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = body?.detail ?? body?.message;
    if (response.status === 501 || detail === 'not_configured') {
      throw new Error(describeJiraConnectError('not_configured'));
    }
    throw new Error(typeof detail === 'string' ? detail : fallback);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json().catch(() => undefined as T);
}

function jsonInit(method: string, body: unknown): RequestInit {
  return {
    method,
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
}

function returnQuery(returnPath?: string): string {
  return returnPath ? `?return_path=${encodeURIComponent(returnPath)}` : '';
}

const jiraTrackerPath = (trackerId: string) =>
  `/trackers/${encodeURIComponent(trackerId)}`;

export function startJiraConnect(
  returnPath?: string
): Promise<BitbucketAuthorizationStart> {
  return jiraConnectRequest(
    `/authorize${returnQuery(returnPath)}`,
    'Failed to start the Jira connection',
    { credentials: 'include' }
  );
}

export function completeJiraConnect(body: {
  handle: string;
  name?: string;
  cloud_id?: string;
}): Promise<JiraConnectionStatus> {
  return jiraConnectRequest(
    '/complete',
    'Failed to complete the Jira connection',
    jsonInit('POST', body)
  );
}

export function getJiraConnectionStatus(
  trackerId: string
): Promise<JiraConnectionStatus> {
  return jiraConnectRequest(
    `${jiraTrackerPath(trackerId)}/status`,
    'Failed to read the Jira connection status'
  );
}

export function getJiraSites(
  trackerId: string
): Promise<{ sites: JiraSite[] }> {
  return jiraConnectRequest(
    `${jiraTrackerPath(trackerId)}/sites`,
    'Failed to list the Jira sites for this connection'
  );
}

export function bindJiraSite(
  trackerId: string,
  cloudId: string
): Promise<JiraConnectionStatus> {
  return jiraConnectRequest(
    `${jiraTrackerPath(trackerId)}/binding`,
    'Failed to select the Jira site',
    jsonInit('PUT', { cloud_id: cloudId })
  );
}

export function startJiraReconnect(
  trackerId: string,
  returnPath?: string
): Promise<BitbucketAuthorizationStart> {
  return jiraConnectRequest(
    `${jiraTrackerPath(trackerId)}/reconnect${returnQuery(returnPath)}`,
    'Failed to start the Jira reconnect',
    { method: 'POST', credentials: 'include' }
  );
}

export function completeJiraReconnect(
  trackerId: string,
  handle: string
): Promise<JiraConnectionStatus> {
  return jiraConnectRequest(
    `${jiraTrackerPath(trackerId)}/reconnect/complete`,
    'Failed to complete the Jira reconnect',
    jsonInit('POST', { handle })
  );
}

export async function disconnectJira(trackerId: string): Promise<void> {
  await jiraConnectRequest<void>(
    `${jiraTrackerPath(trackerId)}/disconnect`,
    'Failed to disconnect the Jira connection',
    { method: 'POST' }
  );
}

// GitHub App OAuth API
export interface TrackerAuthMethodsResponse {
  methods: string[];
  github_app_configured: boolean;
}

export async function getTrackerAuthMethods(): Promise<TrackerAuthMethodsResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/trackers/auth-methods'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch tracker auth methods');
  }
  return response.json();
}

export interface GitHubAuthUrlResponse {
  authorization_url: string;
  state: string;
}

export async function getGitHubAuthUrl(): Promise<GitHubAuthUrlResponse> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/auth/github/authorize'
  );
  if (!response.ok) {
    throw new Error('Failed to get GitHub authorization URL');
  }
  return response.json();
}

export interface GitHubInstallation {
  id: string;
  installation_id: number;
  target_type: string;
  target_id: number; // GitHub org/user ID - use this for scope rules
  target_login: string;
  permissions: Record<string, string>;
  repository_selection: string;
  is_suspended: boolean;
  created_at?: string;
}

export async function getGitHubInstallations(): Promise<GitHubInstallation[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/github/installations'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch GitHub installations');
  }
  const data = await response.json();
  return data.installations;
}

export async function getGitHubInstallation(
  installationId: string
): Promise<GitHubInstallation> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/github/installations/${installationId}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch GitHub installation');
  }
  return response.json();
}

export async function unlinkGitHubInstallation(
  installationId: string
): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/github/installations/${installationId}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    throw new Error('Failed to unlink GitHub installation');
  }
}

export interface CompleteGitHubInstallationRequest {
  installation_id: string;
  code?: string;
}

export async function completeGitHubInstallation(
  data: CompleteGitHubInstallationRequest
): Promise<any> {
  // Backend expects installation_id and optional code as query parameters
  const params = new URLSearchParams();
  params.set('installation_id', data.installation_id);
  if (data.code) {
    params.set('code', data.code);
  }

  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/auth/github/complete-installation?${params.toString()}`,
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      errorData.detail || 'Failed to complete GitHub installation'
    );
  }
  return response.json();
}

// Policy Generation API
/** One rule of a tool a generated policy adds or edits. */
export interface PolicyRuleChange {
  expression: string;
  action: 'allow' | 'deny' | 'require_approval' | string;
  approval_workflow?: string | null;
  new: boolean;
  summary: string;
}

/** A tool a generated policy adds or edits, described in plain words. */
export interface PolicyToolChange {
  server?: string | null;
  server_label: string;
  tool: string;
  sentences: string[];
  rules: PolicyRuleChange[];
}

/** An example call evaluated against the current and proposed rules. */
export interface PolicyExampleCheck {
  label: string;
  before: string;
  outcome: string;
  outcome_text: string;
  expected: string;
  ok: boolean;
}

export interface PolicyToolMatch {
  /** Risk if a scoped generated decision is revised to Allow. */
  allow_warning?: string | null;
  enabled?: boolean;
  shadowed?: boolean;
  conditional?: boolean;
  server: string;
  tool: string;
  action: string;
  write_warning?: string | null;
}

export interface GeneratedPolicy {
  deviations?: string[];
  requested_draft?: GeneratedPolicy | null;
  tool_matches?: PolicyToolMatch[];
  yaml: string;
  warnings: string[];
  changes?: PolicyToolChange[];
  /** Example calls run through the evaluator before the preview. */
  checks?: PolicyExampleCheck[];
  /** Set when nothing would change: the rules that already do it. */
  already?: string[] | null;
  /** True when the server confirmed nothing outside `changes` differs. */
  unchanged_elsewhere?: boolean;
  repairs?: string[];
}

/** Something a generated policy named that the account does not have. */
export interface PolicyReferenceProblem {
  kind: 'unknown_server' | 'unknown_tool' | 'unknown_argument' | string;
  message: string;
  server?: string | null;
  tool?: string | null;
  argument?: string | null;
}

/**
 * The AI rule author proposed a tool, server or argument the account does
 * not have. The proposal is never shown as something to save.
 */
export class PolicyReferenceError extends Error {
  problems: PolicyReferenceProblem[];

  constructor(message: string, problems: PolicyReferenceProblem[]) {
    super(message);
    this.name = 'PolicyReferenceError';
    this.problems = problems;
  }
}

async function generatedPolicyOrThrow(
  response: Response,
  fallback: string
): Promise<GeneratedPolicy> {
  if (response.ok) return response.json();
  const errorData = await response.json().catch(() => ({}));
  const detail = errorData?.detail;
  if (detail && detail.code === 'unknown_references') {
    throw new PolicyReferenceError(
      detail.message || fallback,
      Array.isArray(detail.problems) ? detail.problems : []
    );
  }
  throw new Error(extractErrorMessage(errorData, fallback));
}

export async function generatePolicy(options: {
  retryAuth?: boolean;
  prompt: string;
  includeCurrentConfig?: boolean;
  scopeMcpServerName?: string;
  scopeToolName?: string;
  signal?: AbortSignal;
}): Promise<GeneratedPolicy> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/policies/generate', {
    retryAuth: options.retryAuth,
    method: 'POST',
    signal: options.signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      prompt: options.prompt,
      include_current_config: options.includeCurrentConfig ?? true,
      ...(options.scopeMcpServerName
        ? { scope_mcp_server_name: options.scopeMcpServerName }
        : {}),
      ...(options.scopeMcpServerName && options.scopeToolName
        ? { scope_tool_name: options.scopeToolName }
        : {}),
    }),
  });
  return generatedPolicyOrThrow(response, 'Failed to generate a policy file');
}

export async function generatePolicyFromAudit(options?: {
  startDate?: string;
  endDate?: string;
  signal?: AbortSignal;
}): Promise<GeneratedPolicy> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/policies/generate-from-audit',
    {
      method: 'POST',
      signal: options?.signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        start_date: options?.startDate || null,
        end_date: options?.endDate || null,
      }),
    }
  );
  return generatedPolicyOrThrow(
    response,
    'Failed to generate a policy file from audit logs'
  );
}

/**
 * What a budget counts. `api_equivalent_estimate` is all usage at API prices,
 * subscription usage included: an estimate, never a bill, and alert-only.
 */
export type BudgetBasis = 'metered' | 'api_equivalent_estimate';

export interface BudgetPolicy {
  crossing?: string | null;
  id: string;
  subject_type: string;
  subject_id: string | null;
  model_alias: string | null;
  period: 'hourly' | 'daily' | 'weekly' | 'monthly' | 'yearly' | 'all_time';
  hard_limit_usd: number | null;
  soft_limit_usd: number | null;
  notify_on_soft: boolean;
  notify_on_hard: boolean;
  notification_user_ids: string[] | null;
  notification_team_ids: string[] | null;
  notification_emails: string[] | null;
  // Spend within the policy's CURRENT period window (today for daily, this
  // month for monthly, ...), computed server-side from the period-aligned
  // budget spend buckets. Optional for backward compatibility.
  current_spend_usd?: number | null;
  /** Absent on servers that only know metered budgets. */
  basis?: BudgetBasis;
  /** ESTIMATE, not a bill. Set only for `api_equivalent_estimate`. */
  current_estimate_usd?: number | null;
  period_start?: string | null;
  period_end?: string | null;
}

export interface BudgetPolicyCreate {
  basis?: BudgetBasis;
  subject_type: string;
  subject_id: string | null;
  model_alias: string | null;
  period: string;
  hard_limit_usd: number | null;
  soft_limit_usd: number | null;
  notify_on_soft: boolean;
  notify_on_hard: boolean;
  notification_user_ids: string[] | null;
  notification_team_ids: string[] | null;
  notification_emails: string[] | null;
}

export async function getBudgetPolicies(
  subject_type?: string,
  subject_id?: string,
  basis?: BudgetBasis | 'all'
): Promise<BudgetPolicy[]> {
  const params = new URLSearchParams();
  // Without it the server lists metered budgets only.
  if (basis) params.append('basis', basis);
  if (subject_type) params.append('subject_type', subject_type);
  if (subject_id) params.append('subject_id', subject_id);
  const q = params.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/budget/policies${q ? '?' + q : ''}`
  );
  if (!response.ok)
    throw new ApiError('Failed to fetch budget rules', response.status);
  return response.json();
}

export async function createBudgetPolicy(
  data: BudgetPolicyCreate
): Promise<BudgetPolicy> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/budget/policies', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  });
  if (!response.ok) throw new Error('Failed to create budget');
  return response.json();
}

export async function updateBudgetPolicy(
  id: string,
  data: Partial<BudgetPolicyCreate>
): Promise<BudgetPolicy> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/budget/policies/${id}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }
  );
  if (!response.ok) throw new Error('Failed to update budget');
  return response.json();
}

export async function deleteBudgetPolicy(id: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/budget/policies/${id}`,
    {
      method: 'DELETE',
    }
  );
  if (!response.ok) throw new Error('Failed to delete budget');
}

// --- Approval bypasses (approval / notification fatigue escape hatch) -------

/**
 * Fetch the calling user's current bypass state.
 *
 * Drives the console warning banner. Deliberately cheap so it can be polled.
 */
export async function getApprovalBypassStatus(
  poll = false
): Promise<ApprovalBypassStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/approval-bypasses/status',
    { poll }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch approval bypass status');
  }
  return response.json();
}

/** List every active bypass in the account (including teammates'). */
export async function listApprovalBypasses(): Promise<ApprovalBypass[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/approval-bypasses');
  if (!response.ok) {
    throw new Error('Failed to fetch approval bypasses');
  }
  return response.json();
}

/**
 * Open a time-boxed bypass for the current user.
 *
 * `durationMinutes` is required and server-capped - there is intentionally no
 * way to express an indefinite bypass.
 */
export async function createApprovalBypass(params: {
  mode: ApprovalBypassMode;
  durationMinutes: number;
  managedAgentId?: string | null;
  reason?: string | null;
}): Promise<ApprovalBypass> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/approval-bypasses', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      mode: params.mode,
      duration_minutes: params.durationMinutes,
      managed_agent_id: params.managedAgentId ?? null,
      reason: params.reason ?? null,
      created_via: 'console',
    }),
  });
  if (!response.ok) {
    throw new Error('Failed to create approval bypass');
  }
  return response.json();
}

/** End a single bypass early. */
export async function revokeApprovalBypass(
  bypassId: string
): Promise<ApprovalBypass> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/approval-bypasses/${bypassId}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    throw new Error('Failed to revoke approval bypass');
  }
  return response.json();
}

/** Revoke every active bypass in the account - the "panic off" button. */
export async function revokeAllApprovalBypasses(): Promise<ApprovalBypass[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/approval-bypasses/revoke-all',
    {
      method: 'POST',
    }
  );
  if (!response.ok) {
    throw new Error('Failed to revoke approval bypasses');
  }
  return response.json();
}

// --- Account kill switch (org-level emergency halt) --------------------------

/**
 * Fetch the account's current kill-switch state.
 *
 * Drives the halted-state banner; deliberately cheap so it can be polled.
 */
export async function getKillSwitchStatus(
  poll = false
): Promise<KillSwitchStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/kill-switch/status',
    { poll }
  );
  if (!response.ok) {
    throw new Error('Failed to fetch kill switch status');
  }
  return response.json();
}

/**
 * Halt one or more traffic classes for the account.
 *
 * Omitting `scopes` halts everything (the emergency stop). Requires the
 * `manage_kill_switch` permission server-side.
 */
export async function activateKillSwitch(params: {
  expected_account_id?: string;
  scopes?: KillSwitchScope[];
  reason?: string | null;
}): Promise<KillSwitchStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/kill-switch/activate',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        expected_account_id: params.expected_account_id,
        scopes: params.scopes,
        reason: params.reason ?? null,
      }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? 'Failed to activate the kill switch');
  }
  return response.json();
}

/**
 * Re-enable one or more traffic classes (staged recovery).
 *
 * Each scope lifts independently: restore the gateway first, verify
 * behavior, then tools, then flows.
 */
export async function deactivateKillSwitch(params: {
  expected_account_id?: string;
  expected_activation?: Record<string, string>;
  scopes?: KillSwitchScope[];
  reason?: string | null;
}): Promise<KillSwitchStatus> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/kill-switch/deactivate',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        expected_account_id: params.expected_account_id,
        expected_activation: params.expected_activation,
        scopes: params.scopes,
        reason: params.reason ?? null,
      }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? 'Failed to lift the kill switch');
  }
  return response.json();
}

/** The event types an endpoint can subscribe to, and the delivery contract. */
export async function getWebhookCatalogue(): Promise<WebhookCatalogue> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/event-webhooks/catalogue'
  );
  if (!response.ok) {
    throw new ApiError(
      'Failed to fetch the webhook catalogue',
      response.status
    );
  }
  return response.json();
}

/** List this account's outbound webhook endpoints, newest first. */
export async function getWebhookEndpoints(): Promise<WebhookEndpoint[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/event-webhooks/endpoints'
  );
  if (!response.ok) {
    throw new Error('Failed to fetch webhook endpoints');
  }
  return response.json();
}

/**
 * Register an endpoint.
 *
 * The response is the one and only time the signing secret is readable, so
 * the caller must show it before discarding it.
 */
export async function createWebhookEndpoint(params: {
  url: string;
  description?: string | null;
  event_types: string[];
}): Promise<WebhookEndpointCreated> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/event-webhooks/endpoints',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        url: params.url,
        description: params.description ?? null,
        event_types: params.event_types,
      }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      body?.detail ?? 'Failed to create the webhook endpoint',
      response.status
    );
  }
  return response.json();
}

/** Update an endpoint's URL, filter, description or active flag. */
export async function updateWebhookEndpoint(
  endpointId: string,
  params: {
    url?: string;
    description?: string | null;
    event_types?: string[];
    active?: boolean;
  }
): Promise<WebhookEndpoint> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/event-webhooks/endpoints/${endpointId}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      body?.detail ?? 'Failed to update the webhook endpoint',
      response.status
    );
  }
  return response.json();
}

/** Delete an endpoint and its delivery history. */
export async function deleteWebhookEndpoint(endpointId: string): Promise<void> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/event-webhooks/endpoints/${endpointId}`,
    { method: 'DELETE' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      body?.detail ?? 'Failed to delete the webhook endpoint',
      response.status
    );
  }
}

/** Queue a `webhook.test` event to one endpoint, ignoring its filter. */
export async function sendWebhookTest(
  endpointId: string
): Promise<{ event_id: string | null; queued: number }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/event-webhooks/endpoints/${endpointId}/test`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      body?.detail ?? 'Failed to queue the test event',
      response.status
    );
  }
  return response.json();
}

/** Recent deliveries, optionally narrowed to one endpoint or one status. */
export async function getWebhookDeliveries(params?: {
  endpointId?: string;
  status?: string;
  limit?: number;
}): Promise<WebhookDelivery[]> {
  const query = new URLSearchParams();
  if (params?.endpointId) query.set('endpoint_id', params.endpointId);
  if (params?.status) query.set('delivery_status', params.status);
  if (params?.limit) query.set('limit', String(params.limit));
  const suffix = query.toString() ? `?${query.toString()}` : '';
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/event-webhooks/deliveries${suffix}`
  );
  if (!response.ok) {
    throw new Error('Failed to fetch webhook deliveries');
  }
  return response.json();
}

/**
 * Re-queue one event id to every endpoint that already received it.
 *
 * The original rows are untouched, so a dead-lettered attempt stays on the
 * record and the receiver sees the same event id in a new delivery.
 */
export async function replayWebhookEvent(
  eventId: string
): Promise<{ event_id: string; queued: number }> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/event-webhooks/deliveries/${eventId}/replay`,
    { method: 'POST' }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(
      body?.detail ?? 'Failed to replay the event',
      response.status
    );
  }
  return response.json();
}

export interface ConfigurationCapabilities {
  basic_budgets: boolean;
  single_user_approvals: boolean;
  advanced_budget_administration: boolean;
  advanced_approvals: boolean;
  /** The plan has custom model prices (price overrides). */
  custom_model_prices?: boolean;
}

let customPricesCheck: {
  token: string | null;
  value: Promise<boolean>;
} | null = null;

/**
 * Whether the account's plan has custom model prices, asked once per
 * sign-in. When the check itself fails the answer is yes, which keeps the
 * old behaviour (the passive read then handles its own 402).
 */
export function customModelPricesReadable(): Promise<boolean> {
  const token = localStorage.getItem('accessToken');
  if (!customPricesCheck || customPricesCheck.token !== token) {
    customPricesCheck = {
      token,
      value: getConfigurationCapabilities()
        .then((caps) => caps.custom_model_prices !== false)
        .catch(() => true),
    };
  }
  return customPricesCheck.value;
}

export async function getConfigurationCapabilities(): Promise<ConfigurationCapabilities> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/configuration-capabilities'
  );
  if (!response.ok)
    throw new Error('Configuration capabilities are unavailable');
  return response.json();
}

export {
  createLegalHold,
  createPeriodExport,
  downloadEvidence,
  downloadEvidenceMember,
  getAuditChainSegment,
  getAuditChainStatus,
  getEvidenceStatus,
  getRetentionSettings,
  listAuditChainCheckpoints,
  listEvidenceMembers,
  listLegalHolds,
  listSigningKeys,
  previewRetentionPurge,
  readEvidenceMember,
  releaseLegalHold,
  rotateSigningKey,
  updateRetentionSettings,
  verifyAuditChain,
} from './records-api';
export type {
  BinaryDownload,
  ChainBreak,
  ChainCheckpoint,
  ChainSegment,
  ChainStatus,
  ChainVerifyResult,
  EvidenceMember,
  EvidenceMemberList,
  EvidenceStatus,
  LegalHold,
  PurgePreview,
  RetentionClass,
  RetentionSettings,
  SigningKey,
  SigningKeyList,
} from './records-api';

/** One agent tool reported by opt-in workstation discovery. */
export interface DiscoveredAgentCandidate {
  id: string;
  display_name?: string | null;
  hostname?: string | null;
  agent_kind: string;
  agent_version: string | null;
  workstation_fingerprint: string;
  config_path_hash: string;
  mcp_server_count: number;
  enrolled: boolean;
  os_family: string | null;
  status: 'new' | 'onboarded' | 'ignored';
  managed_agent_id: string | null;
  first_seen_at: string;
  last_seen_at: string;
}

/** Capped console list plus the full matching count. */
export interface DiscoveryCandidatePage {
  items: DiscoveredAgentCandidate[];
  total: number;
  truncated: boolean;
}

/**
 * List candidates reported by `preloop agents discover --report`.
 * GET /api/v1/agents/discovery-candidates
 *
 * `items` is at most the server cap. `total` counts every match, and
 * `truncated` is true when the fleet is larger than `items`.
 */
export async function getDiscoveryCandidates(
  statuses: Array<DiscoveredAgentCandidate['status']> = []
): Promise<DiscoveryCandidatePage> {
  const params = new URLSearchParams();
  statuses.forEach((status) => params.append('status', status));
  const query = params.toString();
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/discovery-candidates${query ? `?${query}` : ''}`
  );
  if (!response.ok) {
    throw new Error('Failed to load discovered agents');
  }
  return response.json();
}

/**
 * Mark a discovery candidate ignored, or put it back to new.
 * PATCH /api/v1/agents/discovery-candidates/{id}
 */
export async function updateDiscoveryCandidate(
  candidateId: string,
  status: 'new' | 'ignored'
): Promise<DiscoveredAgentCandidate> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/agents/discovery-candidates/${encodeURIComponent(candidateId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ status }),
    }
  );
  if (!response.ok) {
    throw new Error('Failed to update discovered agent');
  }
  return response.json();
}

export interface HostedModelCatalog {
  models: Array<{
    id: string;
    name: string;
    provider_name: string;
    model_identifier: string;
    alias: string;
    tariff: {
      input_price_per_1k: number;
      output_price_per_1k: number;
      request_price: number;
    } | null;
    available: boolean;
    operated_by: string;
    billed_to: 'allowance';
    own_alias_shadowing: boolean;
  }>;
  allowance: {
    kind: 'one_time' | 'monthly';
    included_usd: number | null;
    spent_usd: number | null;
    held_usd: number | null;
    remaining_usd: number | null;
    reset_at: string | null;
    coverage: 'known' | 'unknown';
  };
}

/** Account-bound, authenticated hosted inventory; absent on OSS backends. */
export async function getHostedModels(): Promise<HostedModelCatalog> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/account/hosted-models'
  );
  if (!response.ok) throw new Error('Could not load built-in hosted models.');
  return response.json();
}

export interface PolicyEvaluationResult {
  model_decision?: string | null;
  decision: string;
  matched_rule: string | null;
  description?: string;
  checked_rules: {
    id: string;
    expression: string | null;
    matched: boolean;
    error: string | null;
  }[];
  also_matched_rule_ids: string[];
}

export async function evaluatePolicy(
  body: Record<string, unknown>
): Promise<PolicyEvaluationResult> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/policies/evaluate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(extractErrorMessage(errorData, 'Failed to simulate rules'));
  }
  return response.json();
}

// Governance review (#1712). Served by the governance_review extension plugin;
// the console calls these only when /features reports the capability.

export type GovernanceReviewMode =
  'on_platform' | 'on_own_model' | 'off' | 'off_over_budget';

export type GovernanceRuleClass = 'must' | 'prefer';

export interface GovernanceWatchlistRule {
  rule_ref: string;
  class: GovernanceRuleClass;
  kind: string;
  check: string;
  source?: string | null;
  signals: string[];
  thresholds: Record<string, unknown>;
}

export interface GovernanceWatchlist {
  policy_document_version: number;
  fingerprint: string;
  rules: GovernanceWatchlistRule[];
  /** Bounded copy of the prose the per-session summaries read. */
  policy_text?: string;
  policy_text_truncated?: boolean;
  /** Hidden `governance-rule` blocks left from the old policy format. */
  legacy_rule_blocks?: number;
}

export interface GovernancePolicyVersion {
  id: string;
  version: number;
  body_markdown: string;
  is_active: boolean;
  source: string;
  created_by_id?: string | null;
  created_at: string;
  watchlist_fingerprint: string;
}

export interface GovernancePolicyDocument extends GovernancePolicyVersion {
  watchlist: GovernanceWatchlist;
}

export interface GovernanceReviewSettings {
  model_analysis_override?: boolean | null;
  model_analysis_default?: boolean;
  model_analysis_override_available?: boolean;
  model_analysis_enabled?: boolean;
  mode: GovernanceReviewMode;
  stored_mode?: GovernanceReviewMode;
  effective_reason?: string | null;
  analysis_opt_in_required?: boolean;
  analysis_opt_in_help?: string;
  analysis_model_id?: string | null;
  analysis_model_alias?: string | null;
  platform_analysis_model?: string | null;
  own_model_exempt: boolean;
  mode_changed_at?: string | null;
  mode_changed_by_id?: string | null;
  privacy_line: string;
}

/** Where a measured check's value comes from. */
export type GovernanceThresholdSource =
  'default' | 'policy_document' | 'settings';

export interface GovernanceThresholdField {
  key: string;
  label: string;
  default: number | string;
  minimum?: number | null;
  maximum?: number | null;
  integer: boolean;
  unit?: string | null;
  /** Non-empty for a choice field, such as a model size. */
  choices: string[];
  value: number | string;
  source: GovernanceThresholdSource;
}

export interface GovernanceThresholdGroup {
  kind: string;
  label: string;
  help: string;
  fields: GovernanceThresholdField[];
}

/** The numbers the measured checks read, next to the free-text policy. */
export interface GovernanceThresholds {
  groups: GovernanceThresholdGroup[];
  legacy_rule_blocks: number;
}

/** Overrides keyed by check then field. Null restores every default. */
export type GovernanceThresholdOverrides = Record<
  string,
  Record<string, number | string>
> | null;

const GOVERNANCE_BASE = REST_API_PREFIX + '/governance-review';

async function governanceJson<T>(
  path: string,
  fallback: string,
  init: AuthFetchOptions = {}
): Promise<T> {
  const response = await fetchWithAuth(`${GOVERNANCE_BASE}${path}`, init);
  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new ApiError(
      extractErrorMessage(errorData, fallback),
      response.status
    );
  }
  return response.json() as Promise<T>;
}

function jsonBody(method: string, body: unknown): AuthFetchOptions {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
}

/** The active policy. The first read seeds the default template. */
export function getGovernancePolicy(): Promise<GovernancePolicyDocument> {
  return governanceJson('/policy', 'Failed to load the governance policy');
}

/** Saving always inserts a new version; the server compiles its rules. */
export function saveGovernancePolicy(
  bodyMarkdown: string
): Promise<GovernancePolicyDocument> {
  return governanceJson(
    '/policy',
    'Failed to save the governance rules',
    jsonBody('PUT', { body_markdown: bodyMarkdown })
  );
}

/** Versions, newest first. */
export function listGovernancePolicyVersions(
  limit = 50,
  offset = 0
): Promise<GovernancePolicyVersion[]> {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  return governanceJson(
    `/policy/versions?${query}`,
    'Failed to load policy file versions'
  );
}

/** Copies an old body into a new active version. */
export function restoreGovernancePolicyVersion(
  version: number
): Promise<GovernancePolicyDocument> {
  return governanceJson(
    `/policy/versions/${encodeURIComponent(String(version))}/restore`,
    'Failed to restore the policy file version',
    { method: 'POST' }
  );
}

export function getGovernanceThresholds(): Promise<GovernanceThresholds> {
  return governanceJson(
    '/review-settings',
    'Failed to load what the review measures'
  );
}

export function saveGovernanceThresholds(
  overrides: GovernanceThresholdOverrides
): Promise<GovernanceThresholds> {
  return governanceJson(
    '/review-settings',
    'Failed to save what the review measures',
    jsonBody('PUT', { detector_thresholds: overrides })
  );
}

/**
 * Drops the hidden rule blocks of the old policy format. Their numbers move
 * into the review settings; the prose is saved as a new version.
 */
export function convertGovernanceLegacyRules(): Promise<GovernancePolicyDocument> {
  return governanceJson(
    '/policy/convert-legacy-rules',
    'Failed to convert the policy file',
    { method: 'POST' }
  );
}

export function getGovernanceReviewSettings(): Promise<GovernanceReviewSettings> {
  return governanceJson('/settings', 'Failed to load review settings');
}

export function updateGovernanceModelAnalysis(
  override: boolean | null
): Promise<GovernanceReviewSettings> {
  return governanceJson(
    '/model-analysis',
    'Failed to save model analysis',
    jsonBody('PUT', { model_analysis_override: override })
  );
}

export function updateGovernanceReviewSettings(body: {
  mode: GovernanceReviewMode;
  analysis_model_id?: string | null;
}): Promise<GovernanceReviewSettings> {
  return governanceJson(
    '/settings',
    'Failed to save review settings',
    jsonBody('PUT', body)
  );
}

/**
 * The one-click answer to `off_over_budget`. Without a model the server picks
 * the account's default gateway model.
 */
export function keepGovernanceReviewOn(
  analysisModelId?: string | null
): Promise<GovernanceReviewSettings> {
  return governanceJson(
    '/keep-on',
    'Failed to keep the review on',
    jsonBody(
      'POST',
      analysisModelId ? { analysis_model_id: analysisModelId } : {}
    )
  );
}

/** Recording-to-timeline mapping, resolved by the server for every consumer. */
export async function getRuntimeSessionMediaSync(
  sessionId: string
): Promise<import('./types').MediaSyncResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/runtime-sessions/${encodeURIComponent(sessionId)}/media-sync`
  );
  if (!response.ok)
    throw new Error(`Could not load recording timing (${response.status})`);
  return response.json();
}

export interface RunnerOwnerNotice {
  id: string;
  title: string;
  message: string;
  href: string;
  created_at: string;
}

export async function getRunnerOwnerNotices(
  poll = false
): Promise<RunnerOwnerNotice[]> {
  const response = await fetchWithAuth(`${REST_API_PREFIX}/runner-notices`, {
    poll,
  });
  if (!response.ok)
    throw new ApiError('Could not load runner notifications', response.status);
  return response.json();
}

// Azure DevOps service hook setup. Same response model as the Bitbucket Data
// Center webhook endpoints; the secret is returned once, on rotation only.

export interface AzureDevOpsWebhookRegistration {
  status: string;
  ids?: string[];
  [key: string]: unknown;
}

export interface AzureDevOpsWebhookStatus {
  last_ignored_reason?: string | null;
  review_requests?: {
    last_poll_at?: string;
    poll_error?: string | null;
    recent?: Array<{
      repository_id: string;
      number: number;
      kind: string;
      flow_id: string | null;
      reason: string;
      at: string;
    }>;
  };
  callback_url: string | null;
  callback_configured: boolean;
  required_events: string[];
  signature: 'configured' | 'missing_secret' | string;
  registration: AzureDevOpsWebhookRegistration | null;
  instructions: string;
  header_name: string;
  /** Plain secret, present only in the rotation response. */
  secret?: string;
}

async function azureDevOpsWebhookError(
  response: Response,
  fallback: string
): Promise<Error> {
  const body = await response.json().catch(() => ({}));
  const detail = body?.detail ?? body?.message;
  return new Error(typeof detail === 'string' ? detail : fallback);
}

function azureDevOpsWebhookPath(trackerId: string): string {
  return `${REST_API_PREFIX}/trackers/${encodeURIComponent(trackerId)}/azure-devops/webhook`;
}

export async function getAzureDevOpsWebhookStatus(
  trackerId: string,
  check = false
): Promise<AzureDevOpsWebhookStatus> {
  const response = await fetchWithAuth(
    `${azureDevOpsWebhookPath(trackerId)}?check=${check ? 'true' : 'false'}`
  );
  if (!response.ok) {
    throw await azureDevOpsWebhookError(
      response,
      'Failed to read the Azure DevOps service hook status'
    );
  }
  return response.json();
}

export async function rotateAzureDevOpsWebhookSecret(
  trackerId: string
): Promise<AzureDevOpsWebhookStatus> {
  const response = await fetchWithAuth(
    `${azureDevOpsWebhookPath(trackerId)}/secret`,
    { method: 'POST' }
  );
  if (!response.ok) {
    throw await azureDevOpsWebhookError(
      response,
      'Failed to generate the Azure DevOps webhook secret'
    );
  }
  return response.json();
}

export async function registerAzureDevOpsWebhook(
  trackerId: string
): Promise<AzureDevOpsWebhookStatus> {
  const response = await fetchWithAuth(
    `${azureDevOpsWebhookPath(trackerId)}/register`,
    { method: 'POST' }
  );
  if (!response.ok) {
    throw await azureDevOpsWebhookError(
      response,
      'Failed to register the Azure DevOps service hooks'
    );
  }
  return response.json();
}

export interface RefinalizePreview {
  selected_result?: unknown;
  eligible: boolean;
  digest: string;
  gates: Record<string, { passed: boolean; reason?: string }>;
  publication?: { would_publish?: boolean; reason?: string };
  refinalization?: { at: string; user_name: string };
}

/** Preview by default; applying pins the exact reviewed stored state. */
export async function refinalizeExecution(
  executionId: string,
  digest?: string
): Promise<RefinalizePreview> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/flows/executions/${encodeURIComponent(executionId)}/refinalize`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        dry_run: !digest,
        ...(digest ? { expected_digest: digest } : {}),
      }),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      body.detail?.message ||
        (typeof body.detail === 'string'
          ? body.detail
          : 'The saved review could not be re-finalized. Preview again.')
    );
  }
  return response.json();
}

export interface SubscriptionQuotaWindow {
  key: string;
  label: string;
  observed_at: string;
  scope_ref: string | null;
  at_limit: boolean | null;
  state: 'current' | 'recent' | 'stale' | 'reset';
  source: 'gateway_headers' | 'device' | 'provider_api' | 'derived';
  remaining_percent: number | null;
  used_percent: number | null;
  resets_at: string | null;
  window_minutes: number | null;
  status: string | null;
}

export interface SubscriptionPerson {
  id: string;
  name: string;
}

export type SubscriptionPeriod = 'monthly' | 'annual';
export type SubscriptionBasis = 'per_seat' | 'flat';
export interface SubscriptionPrice {
  amount: string | null;
  source: 'manual' | 'list' | 'none';
  reason?: string | null;
  currency: string;
  billing_period: SubscriptionPeriod;
  basis: SubscriptionBasis;
}

export interface SubscriptionCatalog {
  as_of: string;
  plans: {
    key: string;
    label: string;
    provider: string;
    price_basis: SubscriptionBasis;
    prices: Partial<Record<SubscriptionPeriod, string>>;
    price_options: Partial<Record<SubscriptionPeriod, string[]>>;
    tiers: Record<string, Partial<Record<SubscriptionPeriod, string>>>;
  }[];
}

export interface SubscriptionOverview {
  active: number;
  seats: number;
  unpriced: number;
  monthly: Record<string, string>;
  parent?: { name: string; count: number } | null;
}

export type SubscriptionEditor =
  | { kind: 'subscription'; group?: ProviderSubscription }
  | {
      kind: 'seat';
      group: ProviderSubscription;
      seat?: ProviderSubscriptionSeat;
    };

const subscriptionPath = REST_API_PREFIX + '/account/subscriptions';

export async function subscriptionOptions(): Promise<
  [SubscriptionCatalog, SubscriptionPerson[]]
> {
  const read = async <T>(path: string): Promise<T> => {
    const response = await fetchWithAuth(subscriptionPath + path);
    if (!response.ok) throw new Error('Could not load plans and members.');
    return response.json();
  };
  return Promise.all([
    read<SubscriptionCatalog>('/plans'),
    read<SubscriptionPerson[]>('/members'),
  ]);
}

export async function saveSubscription(
  target: SubscriptionEditor,
  values: Record<string, string | number | null> | null
): Promise<void> {
  const group = target.group;
  let path = group ? '/' + encodeURIComponent(group.id) : '';
  if (target.kind === 'seat') {
    path += '/seats';
    if (target.seat) path += '/' + encodeURIComponent(target.seat.id);
  }
  const exists = target.kind === 'seat' ? target.seat : group;
  const response = await fetchWithAuth(subscriptionPath + path, {
    method: values === null ? 'DELETE' : exists ? 'PATCH' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: values === null ? undefined : JSON.stringify(values),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(
      typeof data.detail === 'string'
        ? data.detail
        : data.detail?.[0]?.msg || 'Could not save your changes. Try again.'
    );
  }
}

export interface ProviderSubscriptionSeat {
  tier?: string | null;
  price?: SubscriptionPrice | null;
  price_override?: string | null;
  id: string;
  email: string | null;
  assigned_user: SubscriptionPerson | null;
  identity_source: string;
  windows?: SubscriptionQuotaWindow[];
  login_ids: string[];
  /** 'claude_org' when known only from enrolled Claude organization devices. */
  source?: 'gateway' | 'claude_org';
  usage_status?: 'routed' | 'no_usage_routed';
  device_count?: number;
}

export interface ProviderSubscription {
  plan_key?: string | null;
  price?: SubscriptionPrice | null;
  seats_seen?: number;
  seats_purchased?: number | null;
  monthly_cost?: string | null;
  monthly_cost_reason?: string | null;
  started_on?: string | null;
  ended_on?: string | null;
  catalog_date?: string | null;
  note?: string | null;
  id: string;
  provider: string;
  provider_label: string;
  plan_label: string | null;
  plan_source: string;
  origin: string;
  unresolved_reason?: string | null;
  owner: SubscriptionPerson | null;
  seats: ProviderSubscriptionSeat[];
}

export interface SubscriptionRow {
  last_used_at?: string | null;
  stale?: boolean;
  subscription_id?: string;
  seat_id?: string;
  identity?: { email: string | null; source: string; status: string };
  id: string;
  provider: string;
  provider_label: string;
  plan: string | null;
  credential_status: string;
  /** Whether a person can sign this login in again here, and must. */
  sign_in?: 'required' | 'available' | null;
  owners: SubscriptionPerson[];
  models: { id: string; name: string }[];
  agents: {
    id: string;
    name: string;
    hostname: string | null;
    owner: SubscriptionPerson | null;
    last_seen_at: string | null;
  }[];
  quota: {
    source: string;
    status: string | null;
    windows: SubscriptionQuotaWindow[];
    details: Record<string, unknown>;
    observed_at: string;
    last_model_name: string | null;
    last_user_name: string | null;
    last_agent_name: string | null;
  } | null;
  created_at: string | null;
  last_reading_at: string | null;
  idle_days: number | null;
  is_idle: boolean;
}

export interface SubscriptionProviderNote {
  provider: string;
  label: string;
  tracked: boolean;
  subscriptions: number;
  note: string;
  /** Where the note says to go, and what the link is called. */
  href?: string | null;
  href_label?: string | null;
}

export interface SubscriptionListResponse {
  overview?: SubscriptionOverview | null;
  provider_subscriptions?: ProviderSubscription[];
  subscriptions: SubscriptionRow[];
  providers: SubscriptionProviderNote[];
}

export interface SubscriptionMergeLogin {
  id: string;
  name: string;
  models: { id: string; name: string }[];
  agents: { id: string; name: string }[];
}

export interface SubscriptionMergePlan {
  keep_login_id: string;
  keep: SubscriptionMergeLogin;
  retire: SubscriptionMergeLogin[];
  revision: string;
}

/** A code for OpenAI's sign-in page, and the state that asks about it. */
export interface CodexSignInCode {
  verification_url: string;
  user_code: string;
  interval: number;
  expires_at: string;
  handle: string;
}

async function postCodexSignIn<T>(
  loginId: string,
  suffix = '',
  body?: unknown
): Promise<T> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/subscriptions/logins/${encodeURIComponent(loginId)}/sign-in${suffix}`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    }
  );
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(
      typeof answer.detail === 'string'
        ? answer.detail
        : 'The sign-in could not continue. Try again.'
    );
  }
  return answer as T;
}

/** Ask OpenAI for a code that signs a stored Codex login in again. */
export function startCodexSignIn(loginId: string): Promise<CodexSignInCode> {
  return postCodexSignIn(loginId);
}

/** Whether the person entered the code; `done` means the login is stored. */
export function checkCodexSignIn(
  loginId: string,
  handle: string
): Promise<{ status: 'pending' | 'done' }> {
  return postCodexSignIn(loginId, '/check', { handle });
}

export async function mergeSubscriptionLogins(
  seatId: string,
  preview?: SubscriptionMergePlan
): Promise<SubscriptionMergePlan> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/subscriptions/seats/${encodeURIComponent(seatId)}/merge-logins`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(
        preview
          ? {
              dry_run: false,
              keep_login_id: preview.keep_login_id,
              preview_revision: preview.revision,
            }
          : { dry_run: true }
      ),
    }
  );
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === 'string'
        ? body.detail
        : 'Could not merge the subscription logins.'
    );
  }
  return response.json();
}

/** Every subscription login on the account and its latest quota windows. */
export async function getSubscriptions(): Promise<SubscriptionListResponse> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/subscriptions`
  );
  if (!response.ok) {
    throw new Error('Failed to load subscriptions');
  }
  return response.json();
}

// ---------------------------------------------------------------------------
// Well-known MCP servers, starter rules and rule hints
// ---------------------------------------------------------------------------

export interface CatalogStarterRule {
  id: string;
  label: string;
  tool: string;
  action: 'allow' | 'deny' | 'require_approval';
  default: boolean;
}

/** A well-known remote MCP server that can be added in one click. */
export interface CatalogServer {
  code_mode?: boolean;
  id: string;
  name: string;
  description: string;
  url: string;
  transport: string;
  auth_type: string;
  suggested_prefix?: string | null;
  prefix_note?: string | null;
  auth_note?: string | null;
  bearer_auth_note?: string | null;
  endpoint_options?: Record<string, string>;
  docs_url: string;
  /** Who runs the server. */
  publisher?: string | null;
  category?: string | null;
  /** A public server without sign-in, run by its publisher, to try with. */
  sample?: boolean;
  /** The main tools the vendor documents, compared on `tools_as_of`. */
  tools?: { name: string; access: 'read' | 'change' }[];
  tools_as_of?: string | null;
  starter_rules: CatalogStarterRule[];
  /** Only on an account server's entry, with the server's tool names. */
  hints?: import('./utils/rule-words').RuleHint[] | null;
  amounts?: import('./utils/rule-words').RuleAmount[] | null;
}

export async function probeMcpOAuth(url: string): Promise<boolean> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/mcp-servers/probe-auth',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url }),
    }
  );
  return response.ok && (await response.json()).oauth === true;
}

export async function getMcpServerCatalog(
  onCapabilities?: (supportsAgentKeys: boolean) => void
): Promise<CatalogServer[]> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/mcp-servers/catalog',
    { cache: 'no-store' }
  );
  if (!response.ok) return [];
  onCapabilities?.(response.headers.get('X-Preloop-Agent-Key-Header') === '1');
  return response.json();
}

/** The catalog entry an account server is recognised as, or null. */
export async function getMcpServerCatalogEntry(
  serverId: string
): Promise<CatalogServer | null> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(serverId)}/catalog-entry`,
    { passive: true }
  );
  if (!response.ok) return null;
  return response.json();
}

export type RuleAction = 'allow' | 'require_approval' | 'deny';

/** A rule in a suggestion draft. */
export interface DraftRule {
  enable_fetch_inspection?: boolean;
  tool: string;
  expression?: string | null;
  action: RuleAction;
  description?: string | null;
  ticked?: boolean;
}

/** A suggested rule that passed every check, in plain words. */
export interface SuggestedRule extends DraftRule {
  write_warning?: string | null;
  id: string;
  sentence: string;
  ticked: boolean;
}

/** An example call and the rules it matches, in evaluation order. */
export interface SuggestionCheck {
  label: string;
  tool: string;
  matches: { rule: string; action: RuleAction }[];
  expected?: RuleAction | null;
}

/** Suggested rules for one server, checked before they are shown. */
export interface CodePreset {
  name: string;
  tool: string;
  rules: SuggestedRule[];
  checks: SuggestionCheck[];
}

export interface RuleSuggestions {
  code_presets?: CodePreset[];
  server_id: string;
  server_label: string;
  has_tools: boolean;
  tool_class?: string | null;
  total_tools?: number;
  checked_tools?: number;
  inventory_version?: string | null;
  next_tool?: string | null;
  excluded_tools?: string[];
  excluded_reasons?: Record<string, string>;
  uncertain_tools?: string[];
  dropped?: string[];
  origin: 'catalog' | 'model' | 'revision' | 'none';
  origin_line?: string | null;
  rules: SuggestedRule[];
  checks: SuggestionCheck[];
  reads_line?: string | null;
  otherwise_line: string;
  workflow?: string | null;
  message?: string | null;
}

/**
 * Suggested rules for a server, or a plain-words revision of a draft.
 *
 * @param waitSeconds How long the server waits for the model before it
 *   answers with no suggestions.
 */
export async function suggestServerRules(
  serverId: string,
  options: {
    instruction?: string;
    codeTool?: string;
    startTool?: string;
    paged?: boolean;
    draft?: DraftRule[];
    waitSeconds?: number;
    signal?: AbortSignal;
  } = {}
): Promise<RuleSuggestions> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(serverId)}/rule-suggestions`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        instruction: options.instruction || null,
        ...(options.codeTool && { code_tool: options.codeTool }),
        draft: options.draft || [],
        ...(options.paged && { paged: true, start_tool: options.startTool }),
        wait_seconds: options.waitSeconds ?? 8,
      }),
      signal: options.signal,
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    throw new Error(
      extractErrorMessage(errorData, 'Suggested rules are not available.')
    );
  }
  return response.json();
}

/** What saving one suggested rule did. */
export interface SavedSuggestedRule {
  tool: string;
  action: RuleAction;
  expression?: string | null;
  status: 'created' | 'updated' | 'exists';
  summary: string;
}

export type PresetChoice = 'default' | 'allow' | 'inspect';
export type ExpectedRule = { id: string; action: string };
export type ExpectedPolicy = ExpectedRule | [ExpectedRule, ExpectedRule] | null;
export type BlanketRemovals = Record<string, ExpectedRule[]>;

export class ShadowedPresetError extends Error {
  constructor(readonly blockers: BlanketRemovals) {
    super('Earlier rules match every call. Review the preset again.');
  }
}

/** Save the suggested rules the user kept ticked. */
export async function saveSuggestedRules(
  serverId: string,
  rules: DraftRule[],
  expectedRules?: Record<string, ExpectedPolicy>,
  readOnlyPreset?: boolean,
  options?: Pick<AuthFetchOptions, 'retryAuth'> & {
    review?: Record<string, { hint: boolean | null; choice: PresetChoice }>;
    removals?: BlanketRemovals;
  }
): Promise<SavedSuggestedRule[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/mcp-servers/${encodeURIComponent(serverId)}/rule-suggestions/save`,
    {
      method: 'POST',
      retryAuth: !readOnlyPreset && options?.retryAuth !== false,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        rules,
        expected_rules: expectedRules,
        read_only_preset: readOnlyPreset,
        preset_review: options?.review,
        remove_every_call: options?.removals,
      }),
    }
  );
  if (!response.ok) {
    const errorData = await response.json().catch(() => ({}));
    if (response.status === 409 && errorData.detail?.remove_every_call)
      throw new ShadowedPresetError(errorData.detail.remove_every_call);
    throw new Error(
      extractErrorMessage(errorData, 'The rules could not be saved.')
    );
  }
  return (await response.json()).results;
}

export interface RecentToolCall {
  inspection?: import('./utils/argument-language').Inspection;
  event_id?: string | null;
  arguments: Record<string, unknown>;
  called_at?: string | null;
  status?: string | null;
}

/** Recent distinct calls of a tool, to test a rule against. Empty on 403. */
export async function getRecentToolCalls(
  toolName: string,
  options?: { recorded: boolean }
): Promise<RecentToolCall[]> {
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/tools/recent-calls?tool_name=${encodeURIComponent(toolName)}${options?.recorded ? '&distinct=false&limit=8' : ''}`,
    { passive: true }
  );
  if (!response.ok && options?.recorded)
    throw new Error(
      response.status === 403
        ? 'You need audit access to preview recorded calls.'
        : 'Recorded calls could not be loaded.'
    );
  if (!response.ok) return [];
  return response.json();
}

/** Post one test message to a Slack incoming webhook. */
export async function sendSlackTestMessage(
  target: { webhook_url: string } | { workflow_id: string }
): Promise<{ ok: boolean; message: string }> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/approval-routes/slack-test',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(target),
    }
  );
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    return {
      ok: false,
      message:
        typeof detail?.detail === 'string'
          ? detail.detail
          : `The test message could not be sent (HTTP ${response.status}).`,
    };
  }
  return response.json();
}
