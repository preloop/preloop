import { installConsoleMotion, tooMany } from '../../console-motion';
import { MOTION } from '../../motion-tokens';
import { canStartRunnerSession, hasPermission } from '../../permissions';
import { sessionsShape, sessionsPath } from './sessions-route';
import type { FormHost } from '../../services/console-form';
import type { SessionsCollection } from './sessions-collection';
import { closeOverviewShell } from '../../utils/overview-bootstrap';
import { hasFleetPermission } from '../../device-fleet-api';
import '../../components/runner-policy-banner';
import {
  LitElement,
  html,
  css,
  unsafeCSS,
  nothing,
  type TemplateResult,
} from 'lit';
import { customElement, query, state } from 'lit/decorators.js';
import { classMap } from 'lit/directives/class-map.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/icon-button/icon-button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '../../components/logo-component';
import '../../components/global-notice';
import {
  PENDING_APPROVALS_EVENT,
  openPersonHelp,
  personHelpLinks,
} from '../../components/console-header';
import { InboxCountEvent } from '../../console-inbox-item';
import '../../components/approval-bypass-banner';
import '../../components/kill-switch-banner';
import '../../components/refused-decisions';
import '../../components/usage-nudge-banner';
import '../../components/console-reload-notice';
import '../../components/capability-extension';
import {
  ciAdministration,
  completeCiCapabilities,
} from '../../ci-administration-api';
import type { Membership } from '../../hierarchy-api';
import { hasCapability } from '../../capabilities';
import consoleStyles from '../../styles/console-styles.css?inline';
import {
  ApiError,
  currentUserProfile,
  getPlanChoice,
  getUserProfile,
  hasConsoleIdentity,
  onUserProfileRead,
  isTokenRefresh,
  hasAnyPermission,
  invalidateUserProfileCache,
  type FeaturesResponse,
  type UserPermissions,
  type UserProfile,
} from '../../api';
import '../../components/permission-denied';
import '../../components/route-loading';
import { consoleRouteLoadingRenderer } from '../../console-loading';
import { ConsoleReadCache, sameScope } from '../../console-read-cache';
import {
  ActionCatalogueStore,
  type ActionCatalogue,
} from '../../services/action-catalogue';
import { unifiedWebSocketManager } from '../../services/unified-websocket-manager';
import { SessionReads } from '../../session-reader-data';
import {
  acceptsConsoleProfile,
  beginConsoleSession,
  currentConsoleSession,
  endConsoleSession,
  hasCurrentConsoleLogin,
  matchesConsoleReader,
  markHistoryTraversal,
  setConsoleReader,
  setConsoleSession,
  settleConsoleSession,
} from '../../console-session';
import {
  enterConsolePage,
  focusConsoleHeading,
} from '../../console-transition';
import '../../components/console-route-skeleton';
import { decisionRoute, flowsRoute } from './flows-route';
import { showToast } from '../../components/confirm-dialog';
import '../../components/plan-choice-screen';
import { consoleDialogStyles } from '../../styles/console-dialog';
import {
  LOCATION_CHANGED,
  Router,
  router,
  warmDestination,
  type RouterLocation,
} from '../../router';
import { inAppDepth } from '../../utils/in-app-history';
import { planPageUrl, premiumFeatureLabel } from '../../utils/premium-features';
import {
  navOwner,
  navigationFoot,
  navigationTree,
  showPeopleAccess,
  type NavAccess,
  type NavEntry,
} from '../../components/console-navigation';
import '../../components/console-navigation';
import { permittedEntries } from '../../components/navigation-growth';
import {
  actionResults,
  addActionsFor,
  WORK_ACTIVITY,
  catalogueActions,
  clearFindCache,
  pageResults,
  portableSwitchUrl,
  findOnlyActions,
  NEW_SESSION_ACTION,
  searchNames,
  type SearchKind,
  type AddAction,
  type FindResult,
  roleActions,
  searchSessions,
  type ObjectSearch,
} from '../../components/console-launchers';
import { whenQuiet } from '../../utils/when-quiet';
import { LinkWarmer, loadWhenIdle, MAIN_PAGES } from '../../console-warm';
import {
  getConsolePreferences,
  getNavigation,
  invalidateConsoleFrame,
  framePageChange,
  forgetBadge,
  getRememberedBadge,
  isNewConsole,
  confirmAccess,
  loadNavigation,
  setConsoleFramesAvailable,
  prepareConsoleFrame,
  preparedConsoleFrame,
  readFrameAccount,
  subscribeConsolePreferences,
  type PreferenceChange,
  openNewForVisit,
  rememberBadge,
} from '../../utils/console-preferences';
import { consolePage, type ConsolePage } from '../../components/console-page';
import { legacyConsolePath } from '../../console-route-aliases';
import { personalAccessRequest } from '../../access-request-route';
import {
  navigationHidden,
  saveNavigationHidden,
} from '../../utils/console-nav-choice';
import { getConsoleReaderIdentity } from '../../utils/console-auth-identity';
import { pageTitle } from '../../utils/page-title';
import { agentOffer } from '../../components/agent-day';
import {
  askPreloopAgent,
  clearPendingAsk,
  type AgentStatus,
} from '../../components/agent-ask';
import {
  SUGGESTION_OPEN_EVENT,
  clearDraft,
  destinationOf,
  hrefFor,
  offerDraft,
  type OpenOutcome,
  type OpenRequest,
} from '../../components/agent-suggestion';
import {
  mounted,
  openForm,
  page,
  startFill,
  stopFill,
} from '../../components/agent-fill';
import type { ReviewSetup } from '../../components/review-setup';

/** Longest wait for `confirmAccess` before another page is built. */
const ACCESS_PATIENCE_MS = 1000;

/** Nav items that require at least one of the listed permissions when RBAC is on. */
const NAV_PERMISSIONS: Record<string, string[]> = {
  '/console/agents': ['view_agents'],
  '/console/flows': ['view_flows'],
  '/console/settings/runners': ['view_flows'],
  '/console/settings/flows': ['view_flows'],
  '/console/settings/device-fleet': ['view_device_fleet'],
  '/console/settings/compliance': ['view_agents'],
  '/console/settings/webhooks': ['view_policies'],
  '/console/settings/inference-hooks': ['manage_policies'],
  '/console/tools': ['view_tools', 'view_policies'],
  '/console/policies': ['view_policies'],
  '/console/governance': ['view_policies', 'view_cost'],
  '/console/trackers': ['view_trackers'],
  '/console/ai-models': ['view_ai_models'],
  '/console/sessions': ['view_runtime_sessions'],
  '/console/runtime-sessions': ['view_runtime_sessions'],
  '/console/artifacts': ['view_runtime_sessions'],
  '/console/delivery-reports': ['view_flows'],
  '/console/cost': ['view_cost'],
  '/console/cost/spend': ['view_cost'],
  '/console/cost/gateway': ['view_cost'],
  '/console/api-usage': ['view_cost'],
  '/console/approvals': ['view_approvals'],
  // One request, opened from a notification, Slack or email. A link that
  // carries a decision token is exempt (see _deniedPermissionForPath).
  '/console/approval': ['view_approvals'],
  '/console/audit': ['view_audit_logs'],
  '/console/settings/roles': ['view_users'],
  '/console/settings/users': ['view_users'],
  '/console/settings/teams': ['view_teams'],
  '/console/settings/invitations': ['invite_users', 'view_users'],
  '/console/settings/account': ['manage_account', 'view_billing'],
  '/console/settings/plan': ['manage_account', 'view_billing'],
  // Audit integrity and exports use view_audit_logs. Retention and holds
  // use view_policies. Either permission is enough to open the page.
  '/console/settings/records': ['view_audit_logs', 'view_policies'],
  // Halting an account is the kill switch permission, not the billing one.
  // The controls used to sit on the account page, where a reader who could
  // not use them still saw them.
  '/console/settings/emergency': ['manage_kill_switch'],
  '/console/settings/subscriptions': ['view_cost'],
  // The API admits account admins only; the page says so to anyone else.
  '/console/settings/claude-organization': ['manage_account'],
};

/**
 * Pages with no nav entry of their own, and the nav item that owns them.
 * `/console/approval/:id` is a single approval opened from a notification
 * or email; it highlights Approvals.
 */
const NAV_ALIASES: Record<string, string[]> = {
  '/console/approvals': ['/console/approval'],
  // Cost per issue is a drill-down of Spend.
  '/console/cost/spend': ['/console/cost/by-issue', '/console/cost/work-items'],
};

const SIDEBAR_BREAKPOINT = 950;

const TOAST_VARIANTS = [
  'primary',
  'success',
  'neutral',
  'warning',
  'danger',
] as const;

/**
 * A view asks for popup chrome with `?window=1` in the URL.
 *
 * The talk window is a real console route inside this shell rather than a
 * separate page: it keeps the session cookie, the theme, the permission gate
 * and the dialog offset without a second bootstrap. All the popup needs is for
 * the shell to stop drawing navigation it cannot use.
 */
export function isWindowChromeRequested(search: string): boolean {
  return new URLSearchParams(search).get('window') === '1';
}

/**
 * The sidebar's rendered width on desktop, published as
 * `--console-main-offset` so that dialogs centre over the content area
 * instead of over the window. Kept in step with the `.sidebar` rule below.
 */
const SIDEBAR_WIDTH_PX = 250;

/**
 * An entry keeps its key across silent filter, tab and dialog replacements.
 * Older browsers can use the router's depth, which also survives replaceState.
 */
function scrollEntryKey(): string {
  return (
    window.navigation?.currentEntry?.key ??
    `${inAppDepth()}:${location.pathname}`
  );
}

/**
 * The new frame's in-flow offset, by width: the 232 px sidebar from
 * 1200 px, the 64 px rail from 768 px, nothing on a phone.
 */
export function newFrameOffset(width: number): number {
  if (width >= 1200) return 232;
  if (width >= 768) return 64;
  return 0;
}

// static styles = [formStyles, css`
//     h2 {}

//     `];

/** Forms the Add menu opens through the mounted page. */
const LAUNCHED_FORMS: ReadonlySet<string> = new Set([
  'person.invite',
  'tracker.connect',
  'github.connect',
  'model.add',
  'server.connect',
  'agent.add',
]);

/** Forms outside the Add menu, with the page component that opens each. */
const FORM_HOSTS: Readonly<Record<string, string>> = {
  'key.issue': 'api-keys-view',
  'chat.connect': 'chat-connections-view',
  'budget.set': 'budget-policy-editor',
  'budget.edit': 'budget-policy-editor',
  'classifier.add': 'policies-view',
};

/**
 * A page this person can reach: in the permitted tree, or below an entry of
 * it. Settings pages are listed inside Settings and checked by permission.
 */
function withinNavigation(href: string, entries: readonly NavEntry[]): boolean {
  return (
    href.startsWith('/console/settings/') ||
    entries.some((entry) =>
      [entry, ...entry.links].some(
        (link) =>
          link.href === href ||
          (link.href !== '/console' && href.startsWith(`${link.href}/`))
      )
    )
  );
}

@customElement('console-shell')
export class ConsoleShell extends LitElement {
  declare location?: RouterLocation;

  @query('#upgrade-modal')
  private _upgradeModal!: HTMLElement;

  @state()
  private _upgradeFeature = '';

  @state()
  private features: FeaturesResponse['features'] = {};
  private serverVersion = '';

  @state()
  private _featuresLoaded = false;
  private _featuresUnavailable = false;
  @state() private _fleetAllowed = false;

  @state()
  private _ciSetupAvailable = false;
  private _cancelCiSetup?: () => void;
  private _cancelActions?: () => void;
  private _cancelPages?: () => void;
  @state() private _labelPending?: Promise<unknown>;

  @state()
  private _permissions: UserPermissions = undefined;

  @state()
  private _permissionsLoaded = false;
  /** Preferences were reset in place, so the profile was dropped. */
  private _scopeReset = false;

  /** True when the profile request failed, so permissions are unknown. */
  @state()
  private _profileUnavailable = false;
  @state() private _profileDenied = false;
  @state() private _choiceUnavailable = false;

  @state()
  private _isSuperuser = false;
  /** Opaque membership and permission revision for the open launchers. */
  @state() private _scope = '';
  @state() private _agentStatus: AgentStatus = 'idle';
  private _agentCache?: ConsoleReadCache;
  private _agentRead = 0;
  /** Keep Chat out of the header and Find until the initial check settles. */
  @state() private _agentDenied?: boolean;
  @state() private _agentNotice = '';
  @state() private _catalogue?: ActionCatalogue;
  private readonly _actions = new ActionCatalogueStore();
  @state() private _actionCache?: ConsoleReadCache;
  @state() private _loadingActions = false;
  private _findSessions?: SessionReads;
  private _form?: AbortController;
  private _unsubscribeLaunchers?: () => void;

  /**
   * The first-login plan choice, as a small state machine.
   *
   * `settled` is the answer for everybody except a brand new account, and it
   * is reached without a single extra request: the profile the shell already
   * fetches carries `plan_choice_made`, and the migration that shipped this
   * stamped every account that existed beforehand. `checking` and `required`
   * both take the console off the screen, because a console behind a
   * question the person has not answered is exactly the half-open state this
   * replaces.
   */
  @state()
  private _planChoice: 'settled' | 'checking' | 'required' = 'settled';

  /** Configured trial length, from the plugin, for the screen's own copy. */
  @state()
  private _planChoiceTrialDays = 0;
  private _planChoiceEmail = '';

  @state()
  private _sidebarOpen = false;

  @state()
  private _isMobile = false;

  @state()
  private _fullBleed = false;

  @state()
  private _currentPath = window.location.pathname;
  @state() private _currentSearch = window.location.search;

  @state()
  private _windowMode = isWindowChromeRequested(window.location.search);

  /** The path the content area was last scrolled for (see below). */
  private _scrolledPath = window.location.pathname;

  /** The active history entry before the router swaps the child. */
  private _pendingEntry?: string;

  /** The entry the content area currently shows, and each entry's offset. */
  private _scrollKey = scrollEntryKey();
  private _entryOffsets = new Map<string, number>();
  private _stopOffsetRestore?: () => void;

  /** Unexpired pending approvals, published by the header for the badge. */
  @state()
  private _pendingApprovalsCount = 0;
  /** Waiting decisions within the count; the new frame's badge shows these. */
  private _pendingDecisions?: number;
  @state() private _partialInbox = false;
  /** False until this scope's count arrived; the last number shows then. */
  @state() private _waitingKnown = false;

  /** The person's frame choice (old or new chrome around the same page). */
  @state()
  private _newFrame = isNewConsole();

  /** The new frame's drawer (labels over the page, rail and phone). */
  @state()
  private _drawerOpen = false;

  /** The person closed the sidebar or the rail (768 px and wider). */
  @state()
  private _navHidden = navigationHidden();
  /** True while a click opens or closes it, so nothing else ever animates. */
  @state()
  private _navMoving = false;
  private _navMotion?: number;

  private _drawerTrigger: HTMLElement | null = null;
  private _unsubscribePreferences?: () => void;
  private _unsubscribeProfile?: () => void;
  private _withdrawnUrl?: string;
  private _profile: UserProfile | null = null;
  /** The account's name for the new top bar (a single membership). */
  @state() private _accountName = '';
  /** Null: nothing to choose from. Undefined: not known yet. */
  private _memberships?: Membership[] | null;
  private _membershipRetry?: number;
  private _identityVersion = 0;
  private _permissionCheck = 0;
  @state() private _finishRevision?: (
    cache: ConsoleReadCache | undefined
  ) => void;
  private _permissionRetry?: number;
  private _accessRevision = '';
  private _membership = '';
  private _cancelOutletMotion?: () => void;
  private readonly _phoneMap = window.matchMedia('(max-width: 640px)');
  @state() private _operatorHome = false;
  @state() private _activityOpen = false;
  private _onResize = () => this._publishMainOffset();
  private _mapWidthChanged = (): void => {
    if (!this._newFrame) return;
    this.requestUpdate();
    if (this.renderRoot.querySelector('console-find-dialog')?.isOpen)
      void this._checkActivityHome();
  };

  private _mediaQuery?: MediaQueryList;
  private _mediaQueryHandler?: (e: MediaQueryListEvent) => void;

  static styles = [
    consoleDialogStyles,
    unsafeCSS(consoleStyles),
    css`
      /* Two scrollers, both inside the window: .main-content for the page,
         and the sidebar nav for a menu taller than the window. The shell is
         exactly the window tall (dvh where supported, so mobile browser bars
         do not clip it) and nothing inside may grow the document. */
      :host {
        display: block;
        height: 100vh;
        height: 100dvh;
        overflow: hidden;
      }

      a:hover {
        text-decoration: none;
      }

      .console-container {
        display: flex;
        flex-direction: row;
        height: 100%;
      }

      .console-container[hidden] {
        display: none;
      }

      /* The sidebar is a card-level surface next to the page, separated by
         a hairline rather than by a second gray step. */
      .sidebar {
        width: 250px;
        flex-shrink: 0;
        display: flex;
        flex-direction: column;
        height: 100%;
        min-height: 0;
        overflow: hidden;
        transition:
          width 0.2s ease,
          transform 0.25s ease;
        background-color: var(--console-surface);
        border-right: 1px solid var(--console-hairline);
        z-index: 100;
      }

      /* Desktop: when closed, sidebar is fully hidden (hamburger only) */
      .sidebar.closed {
        width: 0;
        min-width: 0;
        overflow: hidden;
        padding: 0;
        border-right-width: 0;
      }

      .sidebar-wrapper {
        position: relative;
        display: flex;
        flex-shrink: 0;
        height: 100%;
        min-height: 0;
      }

      .sidebar-backdrop {
        display: none;
        position: fixed;
        inset: 0;
        background: rgba(0, 0, 0, 0.4);
        z-index: 99;
        opacity: 0;
        transition: opacity 0.25s ease;
      }

      @media (max-width: 950px) {
        .sidebar {
          position: fixed;
          left: 0;
          top: 0;
          bottom: 0;
          width: 260px;
          max-width: 85vw;
          transform: translateX(-100%);
          box-shadow: var(--sl-shadow-large);
        }

        .sidebar.open {
          transform: translateX(0);
        }

        .sidebar.closed {
          width: 260px;
          min-width: 260px;
        }

        .sidebar-backdrop.visible {
          display: block;
          opacity: 1;
        }
      }

      /* New frame: a phone opens Menu from the bar at the bottom, the only
         Menu there. From 768 px one button hides and shows the sidebar or the
         rail. It is the top bar's first item, so it moves with the bar and the
         page. Its lines, not its hover square, start on the bar's 24 px inset. */
      .frame-nav-toggle {
        display: none;
        position: relative;
        place-items: center;
        width: 32px;
        height: 32px;
        margin-left: -10px;
        padding: 0;
        background: none;
        border: 0;
        border-radius: 4px;
        color: var(--console-body-color);
        cursor: pointer;
        font-size: 18px;
      }
      .frame-nav-toggle:hover {
        background: var(--console-hover-tint);
      }
      .frame-nav-toggle:focus-visible {
        outline: 2px solid var(--console-link-color);
        outline-offset: -2px;
      }
      .frame-nav-toggle .count {
        position: absolute;
        top: -3px;
        left: 17px;
        min-width: 16px;
        height: 16px;
        padding: 0 4px;
        box-sizing: border-box;
        border-radius: 8px;
        background: var(--console-action);
        color: var(--console-page);
        font-size: 11px;
        font-weight: 600;
        line-height: 16px;
        font-variant-numeric: tabular-nums;
      }
      @media (min-width: 768px) {
        .frame-nav-toggle {
          display: grid;
        }
        .frame-new.nav-moving {
          --console-nav-motion: var(--console-motion-duration);
        }
      }
      @media (pointer: coarse) {
        .frame-nav-toggle {
          width: 44px;
          height: 44px;
          margin-left: -16px;
        }
        .frame-nav-toggle .count {
          top: 3px;
          left: 23px;
        }
      }
      .frame-new .main-view .main-content {
        scroll-padding: 18px;
      }
      .agent-indicator {
        display: inline-flex;
        flex: none;
        align-items: center;
        justify-content: center;
        gap: 7px;
        min-width: 36px;
        min-height: 36px;
        padding: 0 8px;
        border: 0;
        border-radius: var(--sl-border-radius-medium);
        background: transparent;
        font: inherit;
        font-size: var(--console-text-body);
        color: var(--console-body-color);
        cursor: pointer;
      }
      .agent-indicator sl-icon {
        font-size: 18px;
      }
      .agent-indicator:hover {
        background: var(--console-hover-tint);
      }
      .agent-indicator:focus-visible {
        outline: 2px solid var(--console-link-color);
        outline-offset: 2px;
      }
      .agent-indicator[data-status='unread'] {
        color: var(--console-link-color);
        font-weight: 600;
      }
      .agent-indicator[data-status='decision'] {
        color: var(--sl-color-warning-800);
      }
      @media (max-width: 1000px) {
        .agent-indicator span {
          display: none;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        .agent-indicator {
          min-width: 44px;
          min-height: 44px;
        }
      }
      /* Account and scope with a single membership: the name, as text. */
      .frame-account {
        display: inline-flex;
        align-items: center;
        gap: 8px;
        min-width: 0;
        /* Keep Find stationary while the account name is loading. */
        width: 222px;
        /* The switcher draws its icon here, so the icon does not move. */
        padding: 0 9px;
        font-size: var(--console-text-body, 14px);
        font-weight: 500;
        color: var(--console-body-color);
      }
      .frame-account span {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      /* The switcher takes the same space when its accounts arrive. */
      @media (min-width: 768px) {
        account-switcher[new-frame] {
          width: 240px;
        }
      }
      @media (max-width: 767px) {
        .frame-account {
          max-width: calc(26vw + 44px);
          padding: 0 9px;
        }
      }

      .main-view {
        flex-grow: 1;
        display: flex;
        flex-direction: column;
        min-width: 0;
        /* The Preloop agent panel pushes the page at 1440 px and wider. */
        margin-right: var(--console-agent-push, 0px);
        overflow-y: hidden;
        background-color: var(--console-page);
      }

      /* Banners keep their natural height; only the routed page expands.
         This also works in popup mode and when more banners are added. */
      .main-view > :not(.main-content) {
        flex: 0 0 auto;
      }

      /* The page is the bottom rung of the ladder and every card sits one
         step above it, in both themes (styles/console-surfaces.css). Slotted
         views inherit the console's compact type scale and tabular figures
         from here, so a new page matches its neighbours without opting in. */
      /* position: relative makes this the containing block of any absolute
         box a view renders, so such a box is clipped and scrolled here
         instead of extending the document behind the shell. */
      .main-content {
        flex: 1 1 0;
        min-height: 0;
        position: relative;
        overflow-y: auto;
        overscroll-behavior: contain;
        padding: var(--console-page-padding-top) var(--console-page-padding-x)
          var(--console-page-padding-bottom);
        display: flex;
        flex-direction: column;
        align-items: center;
        background-color: var(--console-page);
        color: var(--console-body-color);
        font-size: var(--console-text-body);
        font-variant-numeric: tabular-nums;
      }

      .main-content.full-bleed {
        padding: 0;
        overflow: hidden;
      }

      /* The skip target takes focus programmatically only; a ring around the
         whole page would be noise. */
      .main-content:focus {
        outline: none;
      }

      /* Visually hidden until focused, then pinned over the top-left corner
         as the first thing a keyboard user reaches. */
      .skip-link {
        position: absolute;
        left: var(--sl-spacing-small);
        top: var(--sl-spacing-small);
        z-index: 1000;
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-surface-raised, var(--sl-color-neutral-0));
        color: var(--console-link-color, var(--sl-color-primary-600));
        box-shadow: var(--sl-shadow-medium);
        font-weight: 600;
        transform: translateY(calc(-100% - var(--sl-spacing-large)));
      }

      .skip-link:focus {
        transform: none;
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }

      @media (prefers-reduced-motion: no-preference) {
        .skip-link {
          transition: transform 0.15s ease;
        }
      }

      /* A native button, not sl-icon-button, so aria-expanded and
         aria-controls sit on the element that actually takes focus. Matches
         sl-icon-button's look. */
      .nav-toggle-button {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        padding: var(--sl-spacing-x-small);
        border: 0;
        border-radius: var(--sl-border-radius-medium);
        background: none;
        color: var(--sl-color-neutral-600);
        font-size: 1.5rem;
        line-height: 1;
        cursor: pointer;
        transition: color var(--sl-transition-x-fast) ease;
      }

      .nav-toggle-button:hover {
        color: var(--sl-color-primary-600);
      }

      .nav-toggle-button:focus-visible {
        outline: var(--sl-focus-ring);
        outline-offset: var(--sl-focus-ring-offset);
      }

      .main-content > ::slotted(*) {
        width: 100%;
        max-width: var(--console-page-max-width);
      }

      .main-content.full-bleed > ::slotted(*) {
        max-width: none;
        height: 100%;
      }

      @media (max-width: 950px) {
        .main-content {
          padding: var(--console-page-padding-x-compact);
        }
        .main-content.full-bleed {
          padding: 0;
        }
      }

      .logo {
        margin-left: 2px;
        padding: 1rem;
        background-color: transparent;
        display: flex;
        align-items: center;
      }

      .logo img {
        max-width: 150px;
      }

      .sidebar-label {
        margin-left: 0.5rem;
      }

      /* Rows line up with the logo above them: icons centre under the
         badge and labels start under the "P" of the wordmark. Measured in a
         1440px browser: badge spans x=20..50 (centre 35), icons centred at
         31.5, wordmark starts at 62, labels at 58. Both gaps are 4px (icon
         3.5 rounds to the same), so the whole row moves 4px right. Group
         chevrons sit in the gutter left of the icon via a negative margin,
         so they never shift the icon or the label. */
      #console-nav {
        --nav-row-inset: calc(1.25rem + 4px);
      }

      .nav-list {
        list-style: none;
        margin: 0;
        padding: 0;
        font-size: var(--console-text-body);
      }
      /* The logo stays put. The menu is what scrolls, so Settings at the
         foot stays reachable on a short window. Nested section lists are
         not this scroller. */
      #console-nav > .nav-list {
        flex: 1 1 auto;
        min-height: 0;
        overflow-y: auto;
        overscroll-behavior: contain;
      }
      .sidebar-link {
        display: flex;
        align-items: center;
        padding: 0.5em 0.5em 0.5em var(--nav-row-inset);
        color: inherit;
        text-decoration: none;
        border-radius: var(--sl-border-radius-medium);
        border-left: 3px solid transparent;
      }
      .sidebar-link:hover {
        background-color: var(--console-hover-tint);
      }
      .sidebar-link.active {
        background-color: var(--console-selected-tint);
        border-left-color: var(--console-link-color);
        color: var(--console-link-color);
        font-weight: 600;
      }
      .nav-row {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        width: 100%;
      }
      .sidebar-link sl-icon,
      details.nav-section sl-icon {
        font-size: 18px;
        flex: 0 0 auto;
      }
      .sidebar-label {
        font-size: var(--console-text-body);
      }
      details.nav-section {
        width: 100%;
      }
      details.nav-section > summary {
        display: flex;
        align-items: center;
        cursor: pointer;
        padding: 0.5em 0.5em 0.5em var(--nav-row-inset);
        border-left: 3px solid transparent;
        min-height: calc(
          var(--sl-font-size-medium) * var(--sl-line-height-normal)
        );
      }
      details.nav-section > summary::before {
        content: '›';
        width: 0.9em;
        margin-left: -0.9em;
      }
      details.nav-section[open] > summary::before {
        content: '⌄';
      }
      details.nav-section > summary::marker {
        content: '';
      }
      details.nav-section > summary::-webkit-details-marker {
        display: none;
      }
      details.nav-section > summary .sidebar-label {
        margin-left: calc(0.5rem + var(--sl-spacing-x-small));
      }
      details.nav-section > .nav-list {
        padding-left: 1.5rem;
      }
      .nav-section-badge {
        margin-left: auto;
        margin-right: var(--sl-spacing-x-small);
      }
      details.nav-section[open] .nav-section-badge {
        display: none;
      }
      .nav-group-label {
        padding: var(--sl-spacing-small) 0.5em var(--sl-spacing-3x-small);
        font-size: var(--sl-font-size-x-small);
        letter-spacing: 0.04em;
        text-transform: uppercase;
        color: var(--console-meta-color);
      }
      .route-announcement {
        position: absolute;
        width: 1px;
        height: 1px;
        padding: 0;
        margin: -1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
        border: 0;
      }

      .nav-emergency sl-icon,
      .nav-emergency .sidebar-label {
        color: var(--sl-color-danger-600);
      }
    `,
  ];

  private _handleShowUpgradeModal = (event: Event) => {
    // Plans exist only where something is sold. Without the billing plugin
    // the dialog would offer "Upgrade now" to a page that says there is
    // nothing to buy, so the shell drops the request whatever raised it.
    if (this.features['billing'] !== true) return;
    const detail = (event as CustomEvent).detail;
    this._upgradeFeature =
      detail?.code === 'upgrade_required' ? String(detail.feature || '') : '';
    (this._upgradeModal as any).show();
  };

  /**
   * Render a `show-toast` request as the console's toast.
   *
   * Views and the API layer ask for a toast with this event (`detail.message`
   * and an optional `detail.variant`) instead of each importing the toast
   * helper. The shell is the one place that turns it into a visible alert.
   */
  private _handleShowToast = (event: Event) => {
    const detail = (event as CustomEvent).detail as
      { message?: unknown; variant?: unknown } | undefined;
    const message =
      typeof detail?.message === 'string' ? detail.message.trim() : '';
    if (!message) return;
    const variant = TOAST_VARIANTS.find((v) => v === detail?.variant);
    showToast(message, variant ?? 'primary');
  };

  /**
   * Leave the dialog for the plan page.
   *
   * The dialog used to start a checkout for one hardcoded plan. That bought
   * the wrong thing twice over: too much plan for a feature the entry plan
   * already includes, and a refusal for a feature that needs a bigger one.
   * It also left the dialog open on top of whatever happened next. Both
   * actions now close it and hand the decision to the plan page, which knows
   * the catalog, the account's current plan and the price of each.
   */
  private _goToPlans(feature: string) {
    const url = planPageUrl(feature);
    (this._upgradeModal as any)?.hide?.();
    if (!Router.go(url)) this._navigate(url);
  }

  /** "View plans": the whole list, with nothing chosen for the reader. */
  private _viewPlans = () => this._goToPlans('');

  /**
   * "Upgrade now": the same page, with the refused feature named in the
   * query so it opens on the cheapest plan that unlocks it.
   */
  private _upgradeNow = () => this._goToPlans(this._upgradeFeature);

  /** A full page load, for the case where no router claimed the path. */
  private _navigate(url: string): void {
    window.location.assign(url);
  }

  async connectedCallback() {
    super.connectedCallback();
    router.beforePage = this._beforePage;
    this.addEventListener('pointerover', this._aheadOfPage);
    this.addEventListener('pointerdown', this._aheadOfPage);
    installConsoleMotion();
    // Load the authenticated page layouts with their shell, off the public path.
    router.setLoadingRenderer(consoleRouteLoadingRenderer);
    beginConsoleSession();
    window.addEventListener('show-upgrade-modal', this._handleShowUpgradeModal);
    window.addEventListener('show-toast', this._handleShowToast);
    this.addEventListener('keydown', this._handleKeydown);
    this.addEventListener(
      'console-view-heading-ready',
      this._handleHeadingReady
    );
    this.addEventListener('console-view-updated', this._handleHeadingReady);
    this.addEventListener('console-lane-add', this._laneAdd as EventListener);
    this.addEventListener('console-launch', this._laneLaunch as EventListener);
    window.addEventListener(
      SUGGESTION_OPEN_EVENT,
      this._agentOpen as EventListener
    );
    window.addEventListener(LOCATION_CHANGED, this._handleLocationChanged);
    window.addEventListener(
      PENDING_APPROVALS_EVENT,
      this._handlePendingApprovals
    );
    this._mediaQuery = window.matchMedia(
      `(max-width: ${SIDEBAR_BREAKPOINT}px)`
    );
    this._isMobile = this._mediaQuery.matches;
    this._sidebarOpen = !this._mediaQuery.matches; // desktop: visible, mobile: hidden
    this._publishMainOffset();
    this._mediaQueryHandler = (e: MediaQueryListEvent) => {
      this._isMobile = e.matches;
      if (!e.matches) {
        this._sidebarOpen = true;
      } else {
        this._sidebarOpen = false;
      }
    };
    this._mediaQuery.addEventListener('change', this._mediaQueryHandler);
    window.addEventListener('popstate', this._handleLocationChanged);
    window.addEventListener('resize', this._onResize);
    this._phoneMap.addEventListener('change', this._mapWidthChanged);
    this._unsubscribePreferences = subscribeConsolePreferences(
      this._handlePreferencesChanged
    );
    this._newFrame = isNewConsole();
    this._currentPath = window.location.pathname;
    this._currentSearch = window.location.search;

    window.addEventListener('auth-change', this._identityChanged);
    await this._resolveIdentity();
    // A cold list visit has no previous route to trigger the usual handoff.
    // Leave deep links and session readers in charge of their own focus.
    const params = new URLSearchParams(location.search);
    if (
      this._newFrame &&
      this._profile &&
      !this._windowMode &&
      !location.hash &&
      !params.has('sessionId') &&
      !params.has('view') &&
      ([
        '/console/runs',
        '/console/sessions',
        // People, Roles and Connections draw their titles after a read.
        '/console/people',
        '/console/people/invitations',
        '/console/people/roles',
        '/console/settings/roles',
        '/console/agents/connections',
        // Agents and an agent page draw their titles after a read.
        '/console/agents',
      ].includes(location.pathname) ||
        /^\/console\/agents\/[^/]+\/?$/.test(location.pathname) ||
        // A device page draws its own title once the session is live.
        /^\/console\/devices\/[^/]+\/?$/.test(location.pathname) ||
        // Trackers, a tracker and Set up review draw their own titles.
        /^\/console\/(flows\/)?trackers(\/[^/]+)?\/?$/.test(
          location.pathname
        ) ||
        (location.pathname === '/console/flows/new' &&
          params.get('setup') === 'reviews'))
    ) {
      this._initialListFocus = true;
      this._pendingFocusPath = location.pathname;
      void this._focusNewView();
    }
  }

  private _identityChanged = (event: Event): void => {
    if (isTokenRefresh(event)) {
      // Recheck access without tearing down the current page or its cache.
      if (this._unsubscribeProfile) void this._recheckPermissions();
      return;
    }
    // The outlet can disappear before its page gets a chance to retitle
    // the tab. This runs in every window, even while the next profile waits.
    document.title = pageTitle('Console');
    this._identityVersion++;
    this._stopProfileReads();
    setConsoleReader(null);
    this._forgetEntryOffsets();
    // Words asked under the previous identity never reach a later panel.
    clearPendingAsk();
    clearDraft();
    this._scopeReset = false;
    this._accessRevision = '';
    this._findTarget = undefined;
    this._planChoice = 'settled';
    this._planChoiceEmail = '';
    this._profile = null;
    this._permissionsLoaded = this._featuresLoaded = false;
    this._permissions = undefined;
    this._scope = this._accountName = '';
    this._memberships = null;
    this._pendingApprovalsCount = 0;
    this._pendingDecisions = undefined;
    this._partialInbox = this._waitingKnown = false;
    this._ciSetupAvailable = false;
    this._drawerOpen = false;
    // A hidden child can keep polling with the replacement credentials.
    this.replaceChildren();
    this._profileUnavailable = true;
    setConsoleSession(null);
    if (localStorage.getItem('accessToken')) {
      beginConsoleSession();
      void this._resolveIdentity();
    } else {
      this._membership = '';
      settleConsoleSession();
    }
  };

  private _stopProfileReads(): void {
    this._withdrawnUrl = undefined;
    this._cancelPermissionCheck();
    this._finishRevision?.(undefined);
    this._finishRevision = undefined;
    this._unsubscribeProfile?.();
    this._unsubscribeProfile = undefined;
  }

  private _cancelPermissionCheck(): void {
    window.clearTimeout(this._permissionRetry);
    this._permissionCheck++;
  }

  private async _recheckPermissions(canRetry = true): Promise<void> {
    this._cancelPermissionCheck();
    const check = this._permissionCheck;
    const current = (): boolean =>
      check === this._permissionCheck && this.isConnected;
    const previous = this._profile;
    try {
      // Accepted reads go through the same observer as ordinary profile
      // refreshes. The API can also resolve a GET it has since invalidated.
      const profile = await getUserProfile();
      if (!current()) return;
      const accepted = currentUserProfile();
      if (!accepted) this._reconcileProfile(null);
      else if (profile === accepted && this._newFrame && this._profile)
        this._loadNavigation();
    } catch (error) {
      if (!current() || currentUserProfile()) return;
      this._profileDenied = error instanceof ApiError && error.status === 403;
      // Only a verified session can survive a temporary read failure. A
      // permission revision or scope reset has already withdrawn that trust.
      const transient =
        error instanceof TypeError ||
        (error instanceof ApiError && error.status >= 500);
      if (
        transient &&
        previous?.id &&
        previous.account_id &&
        !this._profileUnavailable &&
        hasCurrentConsoleLogin()
      ) {
        if (canRetry) {
          this._permissionRetry = window.setTimeout(() => {
            if (current()) void this._recheckPermissions(false);
          }, 1000);
        }
        return;
      }
      this._reconcileProfile(null);
    }
  }

  private _reconcileProfile = (profile: UserProfile | null): void => {
    const previousCache = currentConsoleSession()?.cache;
    if (hasConsoleIdentity(profile) && matchesConsoleReader(profile)) {
      this._profileDenied = false;
      this._applyProfile(profile);
    } else {
      // Only a committed page removed here can need a fresh child later.
      // During navigation the router assigns the shell its next location first.
      if (
        this.firstElementChild &&
        this.location === router.location &&
        this.location?.pathname === location.pathname &&
        this.location.route.component === this.firstElementChild.localName
      )
        this._withdrawnUrl = location.href;
      this.replaceChildren();
      this._applyProfile(null);
    }
    this._refreshSession();
    // An overlapping refresh may supersede the first GET. Only the shell's
    // accepted reader (or a final withdrawal) settles this revision.
    this._finishRevision?.(currentConsoleSession()?.cache);
    this._finishRevision = undefined;
    if (this._profile && this._withdrawnUrl)
      void this._restoreWithdrawnPage(this._profile);
    if (
      previousCache !== currentConsoleSession()?.cache &&
      this.firstElementChild instanceof LitElement
    )
      this.firstElementChild.requestUpdate();
  };

  private async _restoreWithdrawnPage(profile: UserProfile): Promise<void> {
    // A sibling navigation may still be resolving a stale frame choice.
    // Let its guard enter the shell before considering the old address.
    if (!preparedConsoleFrame() && !(await prepareConsoleFrame())) return;
    await this.updateComplete;
    if (
      this._withdrawnUrl !== location.href ||
      this.firstElementChild ||
      !router.getOutlet()?.contains(this) ||
      this._profile !== profile ||
      !matchesConsoleReader(profile) ||
      this._deniedPermissionForPath(location.pathname)
    )
      return;
    this._withdrawnUrl = undefined;
    await this._restoreRoute();
  }

  private _applyProfile(profile: UserProfile | null): void {
    if (profile) {
      setConsoleReader(profile);
    } else {
      this._accountName = '';
      this._memberships = null;
      this._pendingApprovalsCount = 0;
      this._pendingDecisions = undefined;
      this._partialInbox = this._waitingKnown = false;
      this._findTarget = undefined;
    }
    this._profile = profile;
    this._profileUnavailable = !profile;
    this._fleetAllowed =
      !!profile && hasFleetPermission(profile, 'view_device_fleet');
    this._permissions = profile ? (profile.permissions ?? null) : [];
    this._isSuperuser = profile?.is_superuser === true;
  }

  /** Hiding the slot alone still lets a light-DOM page start private reads. */
  canRenderChildren(): boolean {
    return this._permissionsLoaded
      ? !this._profileUnavailable && !!this._profile
      : !!preparedConsoleFrame()?.profile;
  }

  @state() private _openingNew = false;
  @state() private _openNewFailed = false;

  /** The saved choice could not be read, and the person picked New. */
  private _openNew = async (): Promise<void> => {
    if (this._openingNew) return;
    this._openingNew = true;
    this._openNewFailed = false;
    const opened = await openNewForVisit();
    this._openingNew = false;
    if (!this.isConnected) return;
    if (opened) this._retryProfile();
    else this._openNewFailed = true;
  };

  private _retryProfile = (): void => {
    if (
      !this.isConnected ||
      !this._permissionsLoaded ||
      !this._profileUnavailable
    )
      return;
    this._stopProfileReads();
    this._permissionsLoaded = this._featuresLoaded = false;
    this.replaceChildren();
    closeOverviewShell();
    invalidateUserProfileCache();
    invalidateConsoleFrame();
    beginConsoleSession();
    void this._resolveIdentity();
  };

  private async _resolveIdentity(): Promise<void> {
    const version = ++this._identityVersion;
    const login = getConsoleReaderIdentity();
    const current = (): boolean =>
      version === this._identityVersion && this.isConnected;
    const data = preparedConsoleFrame() ?? (await prepareConsoleFrame());
    if (!data || !current()) return;
    const { features, accountName } = data;
    let { profile } = data;
    // A replacement login can have the same member and account. Its frame
    // must not inherit the previous login's pending choice or account label.
    if (login !== getConsoleReaderIdentity()) profile = null;
    if (profile?.enroll_only) {
      Router.go('/enroll-sign-in');
      return;
    }
    if (profile && !acceptsConsoleProfile(profile)) profile = null;
    if (profile && profile !== currentUserProfile()) {
      // A renewal during the optional choice read must respect any list
      // already seen for this login. Never publish the superseded profile.
      setConsoleReader(profile);
      profile = await getUserProfile().catch(() => null);
      if (!current()) return;
      if (!hasConsoleIdentity(profile) || !matchesConsoleReader(profile))
        profile = null;
    }
    const recovering = this._profileUnavailable && !this.firstElementChild;
    this._profileDenied = data.profileDenied;
    this._choiceUnavailable = !!data.choiceUnavailable;
    // The verified reader outlives a missing choice or a disposed cache.
    // Each attempt owns its callback, so an earlier read cannot reattach.
    if (!data.choiceUnavailable && (profile || hasCurrentConsoleLogin())) {
      this._unsubscribeProfile = onUserProfileRead((next) => {
        if (current()) this._reconcileProfile(next);
      });
    }
    if (!profile) {
      this.replaceChildren();
      this._applyProfile(null);
      this._permissionsLoaded = this._featuresLoaded = true;
      this._refreshSession();
      settleConsoleSession();
      return;
    }
    const readCiSetup = (): void => {
      void ciAdministration
        .capabilities()
        .then((capabilities) => {
          if (current())
            this._ciSetupAvailable =
              completeCiCapabilities(capabilities) &&
              capabilities.can_view === true;
        })
        .catch(() => {
          if (current()) this._ciSetupAvailable = false;
        });
    };
    // Only the Settings pages show its entry.
    this._cancelCiSetup?.();
    if (/^\/console\/settings(\/|$)/.test(location.pathname)) readCiSetup();
    else this._cancelCiSetup = whenQuiet(readCiSetup);
    const membership = JSON.stringify([
      profile.id,
      profile.account_id,
      profile.person_id ?? profile.id,
      getConsolePreferences().scope,
    ]);
    const changed = this._membership && membership !== this._membership;
    this._membership = membership;
    if (changed) this.replaceChildren();
    this._applyProfile(profile);
    this._featuresUnavailable = !features?.features;
    this.features = features?.features ?? {};
    this.serverVersion = features?.server_version ?? '';
    this._accountName = accountName;
    this._memberships = data.memberships;
    const { label } = data;
    this._labelPending = label;
    void label?.then((account) => {
      if (this._labelPending !== label) return;
      this._labelPending = undefined;
      if (!current()) return;
      this._accountName = account.accountName;
      this._memberships = account.memberships;
      this._retryMemberships();
    });
    this._startPlanChoiceCheck(profile);
    this._featuresLoaded = this._permissionsLoaded = true;
    this._newFrame = isNewConsole();
    this._publishMainOffset();
    this._refreshSession();
    settleConsoleSession();
    if (this._newFrame) this._loadNavigation();
    if (changed && router.getOutlet()?.contains(this)) {
      // Only a permitted collection and its portable filters can cross accounts.
      const access = this._navAccess();
      const pages = pageResults(
        navigationTree(access),
        navigationFoot(access),
        access
      );
      const target = portableSwitchUrl(
        location.href,
        new Set(pages.map((page) => page.href))
      );
      history.replaceState(history.state, '', target);
      await router.render(target, { history: 'replace' });
    } else if (recovering && router.getOutlet()?.contains(this)) {
      await this._restoreRoute();
    }
  }

  private _restoreRoute(): Promise<void> {
    this._lastNavigationPath = '';
    return router.render(location.pathname + location.search + location.hash, {
      history: 'replace',
    });
  }

  /**
   * Keep one read cache per verified person, account, scope, impersonation
   * and access revision. Any change disposes the old cache before a new
   * one is published, so no list can read across a boundary.
   */
  private _refreshSession(): void {
    const profile = this._profile;
    const preferences = getConsolePreferences();
    if (
      !this.isConnected ||
      !profile ||
      this._profileUnavailable ||
      !preferences.scope
    ) {
      this._clearLaunchers();
      setConsoleSession(null);
      return;
    }
    const scope = {
      person: profile.person_id || profile.id,
      effectivePerson: profile.id,
      account: profile.account_id,
      scope: `${preferences.scope}${preferences.impersonating ? ':as' : ''}`,
      // The profile's permissions, read for both frames, so entering the new
      // frame (and its navigation read) never rebuilds a warm cache.
      accessRevision: [...(this._permissions ?? ['*'])].sort().join(','),
    };
    const session = currentConsoleSession();
    const cache =
      session && sameScope(session.cache.scope, scope)
        ? session.cache
        : new ConsoleReadCache(scope);
    const agentCache = this._agentEnabled() ? cache : undefined;
    if (this._agentCache !== agentCache) {
      this._agentCache = agentCache;
      this._agentDenied = undefined;
      this._agentNotice = '';
      if (agentCache) void this._checkAgentOffer();
    }
    setConsoleSession({
      enabled: this._newFrame,
      agentOffered: this._agentOffered(),
      peopleAccess: showPeopleAccess(this._navAccess()),
      mcpCodeMode: this.features.mcp_code_mode === true,
      permissions: this._permissions ?? null,
      waiting:
        this._newFrame && session?.cache === cache
          ? session.waiting
          : undefined,
      cache,
    });
    // The classic bell may have finished its preview before the person's
    // frame was known. Even someone with only advisories needs a cold count.
    if (
      this._newFrame &&
      !this._windowMode &&
      (!session?.enabled || session.cache !== cache)
    ) {
      this._pendingApprovalsCount = 0;
      this._pendingDecisions = undefined;
      this._partialInbox = this._waitingKnown = false;
    }
    this._bindLaunchers(cache);
  }

  private _clearLaunchers = (): void => {
    // Runs when the scope's cache is disposed or the scope changes.
    this._forgetEntryOffsets();
    this._unsubscribeLaunchers?.();
    this._unsubscribeLaunchers = undefined;
    this._form?.abort();
    this._form = undefined;
    this._findTarget = undefined;
    this._operatorHome = this._activityOpen = false;
    this._cancelActions?.();
    this._actions.clear();
    this._actionCache = undefined;
    this._loadingActions = false;
    this._catalogue = undefined;
    this._findSessions?.clear();
    this._findSessions = undefined;
    this._scope = '';
    clearFindCache();
  };

  /** The list cache may survive a frame switch. Find and Add must not. */
  private _bindLaunchers(cache: ConsoleReadCache): void {
    const nav = getNavigation();
    const scope = cache.scope;
    if (
      !this._newFrame ||
      this._windowMode ||
      !scope.account ||
      !scope.effectivePerson ||
      (nav &&
        (!nav.permission_revision ||
          nav.scope !== getConsolePreferences().scope))
    ) {
      this._clearLaunchers();
      return;
    }
    const key = nav ? JSON.stringify([scope, nav.permission_revision]) : '';
    if (cache === this._actionCache && key === this._scope) return;
    // Read the catalogue alongside navigation for this verified membership.
    // The first mask can reuse that read. A new revision clears both.
    if (cache !== this._actionCache || this._scope) {
      this._clearLaunchers();
      this._actionCache = cache;
      this._unsubscribeLaunchers = cache.onDispose(this._clearLaunchers);
      this._loadingActions = true;
      // Find and Add ask at once when they open. Until then the page's own
      // reads go first.
      this._cancelActions = whenQuiet(() => {
        if (!this._actions.current) void this._refreshActions();
      });
    }
    if (!nav) return;
    this._loadPages();
    this._scope = key;
    this._catalogue = this._actions.current;
    if (
      nav.children.sessions?.includes('sessions') &&
      this._navAccess().can(['view_runtime_sessions'])
    ) {
      this._findSessions = new SessionReads({
        signedIn: scope.person,
        effectiveUser: scope.effectivePerson,
        account: scope.account,
        scope: scope.scope,
        accessRevision: nav.permission_revision,
      });
    }
  }

  private async _refreshActions(): Promise<ActionCatalogue | undefined> {
    const session = currentConsoleSession();
    if (!session?.enabled || session.cache !== this._actionCache) return;
    const scope = session.cache.scope;
    const read = this._actions.read({
      newConsole: session.enabled,
      signedInPerson: scope.person,
      effectivePerson: scope.effectivePerson,
      account: scope.account,
      scope: scope.scope,
      accessRevision: scope.accessRevision,
    });
    if (this._scope) this._catalogue = read.cached?.catalogue;
    // A cached descriptor can be shown offline. Launch requires a fresh read.
    const snapshot = await read.refreshed.catch(() => undefined);
    if (session.cache !== this._actionCache || session.cache.disposed) return;
    this._loadingActions = false;
    if (!this._scope) return;
    this._catalogue = this._actions.current;
    return snapshot?.catalogue;
  }

  /** Match the operator Briefing and intersect each fleet source with the live mask. */
  private _activityAvailable(): boolean {
    const children = getNavigation()?.children;
    const access = this._navAccess();
    return !!(
      this._scope &&
      !this._phoneMap.matches &&
      children?.home?.includes('briefing') &&
      children.home.includes('map') &&
      access.can(['manage_account']) &&
      ((children.agents?.includes('agents') && access.can(['view_agents'])) ||
        (children.models?.includes('models') &&
          access.can(['view_ai_models'])) ||
        (children.flows?.includes('flows') && access.can(['view_flows'])) ||
        (children.people?.includes('members') && access.can(['view_users'])) ||
        (children.devices?.includes('devices') &&
          access.can(['view_device_fleet'])))
    );
  }

  private async _checkActivityHome(): Promise<void> {
    const cache = this._actionCache;
    if (!cache || !this._activityAvailable()) return;
    // Invited editors may still have the personal Home without the overlay.
    const scope = this._scope;
    const { refresh } = cache.read(
      { resource: 'console.activity-available' },
      async (signal) => {
        const { fetchOutcomes } = await import('../../console-plan-api');
        const result = await fetchOutcomes(signal);
        return (
          result.can_edit &&
          (result.landing === 'briefing' || result.landing === 'start')
        );
      }
    );
    const allowed = await refresh.catch(() => false);
    if (!cache.disposed && cache === this._actionCache && scope === this._scope)
      this._operatorHome = allowed;
  }

  private _refreshFindActions(): void {
    void this._refreshActions();
    void this._checkActivityHome();
    void this._checkAgentOffer();
  }

  /** Recheck when Find opens, even if a previous rollout excluded this member. */
  private async _checkAgentOffer(): Promise<void> {
    const cache = this._agentCache;
    if (!cache || cache.disposed) return;
    const read = ++this._agentRead;
    const offer = await agentOffer();
    const session = currentConsoleSession();
    if (
      read !== this._agentRead ||
      cache.disposed ||
      cache !== this._agentCache ||
      cache !== session?.cache ||
      !this.isConnected
    )
      return;
    this._agentNotice = offer?.notice ?? '';
    this._agentDenied = offer ? !offer.offered : (this._agentDenied ?? false);
    if (!offer || session.agentOffered === offer.offered) return;
    setConsoleSession({ ...session, agentOffered: offer.offered });
    // Routed pages also offer Ask and setup help from the current session.
    if (this.firstElementChild instanceof LitElement)
      this.firstElementChild.requestUpdate();
  }

  private _forms(catalogue?: ActionCatalogue): {
    tree: NavEntry[];
    foot: NavEntry[];
    actions: AddAction[];
    findActions: FindResult[];
  } {
    const access = this._navAccess();
    const mask = this._scope ? getNavigation() : null;
    const tree = permittedEntries(navigationTree(access), mask);
    const foot = permittedEntries(navigationFoot(access), mask);
    const members = tree.some((entry) =>
      entry.links.some((link) => link.href === '/console/people')
    );
    const actions = catalogueActions(
      addActionsFor(access, tree, foot),
      catalogue,
      members
    );
    const findActions: FindResult[] = [
      ...actionResults([
        ...actions,
        ...findOnlyActions(access, tree, catalogue),
      ]),
      ...roleActions(access, members, catalogue),
      ...(this._operatorHome && this._activityAvailable()
        ? [WORK_ACTIVITY]
        : []),
    ];
    // The optional support assistant is checked live by Find.
    for (const [label, value] of personHelpLinks(this.serverVersion, false)) {
      findActions.push({
        kind: 'action',
        id: 'help.' + label,
        label,
        aliases: label === 'Documentation' ? ['Help', 'Docs'] : ['Help'],
        detail: 'Help · Opens in a new tab',
        href: '',
        icon: 'question-circle',
        open: () => {
          if (
            personHelpLinks(this.serverVersion, false).some(
              ([name, url]) => name === label && url === value
            )
          )
            openPersonHelp(value);
        },
      });
    }
    return { tree, foot, actions, findActions };
  }

  /**
   * A Map lane plus asks for the same permitted Add entries as the top bar,
   * filtered to that lane. Nothing is opened until the person picks one.
   */
  private _laneAdd = (
    event: CustomEvent<{
      ids: string[];
      respond: (actions: AddAction[]) => void;
    }>
  ): void => {
    event.stopPropagation();
    const { actions } = this._forms(this._catalogue);
    event.detail.respond(
      actions.filter((action) => event.detail.ids.includes(action.id))
    );
  };

  /** Opening from a lane goes through the same reauthorized launch. */
  private _laneLaunch = (event: CustomEvent<{ id: string }>): void => {
    event.stopPropagation();
    void this._launch(event.detail.id);
  };

  /**
   * A suggestion from the Preloop agent panel, after the person pressed it.
   * The route comes from the console's own table. Navigation and the form's
   * permission are read again; the page or form opens with a history entry,
   * so Back returns. Nothing is saved or sent.
   */
  private _agentOpen = (event: CustomEvent<OpenRequest>): void => {
    const { suggestion, scope, respond } = event.detail;
    event.preventDefault();
    void this._openSuggestion(suggestion, scope).then(respond, () =>
      respond('failed')
    );
  };

  /** The permitted tree, read again before a suggestion opens. */
  private _readNavigation = (): ReturnType<typeof loadNavigation> =>
    loadNavigation();

  private async _openSuggestion(
    suggestion: OpenRequest['suggestion'],
    scope: string
  ): Promise<OpenOutcome> {
    if (!this._newFrame || this._windowMode || !scope || scope !== this._scope)
      return 'denied';
    const spec = destinationOf(suggestion);
    const href = spec.href && hrefFor(suggestion);
    if (!href) return 'failed';
    const origin = location.href;
    const [nav, catalogue] = await Promise.all([
      this._readNavigation(),
      spec.action ? this._refreshActions() : undefined,
    ]);
    if (scope !== this._scope || origin !== location.href) return 'failed';
    if (!nav || (spec.action && !catalogue)) return 'failed';
    const { tree, foot, actions } = this._forms(catalogue);
    const target = new URL(spec.href, location.origin);
    if (
      !spec.permissions.every((p) => hasPermission(this._permissions, p)) ||
      this._deniedPermissionForPath(target.pathname)
    )
      return 'denied';
    const { form } = spec;
    const fill = (): void =>
      startFill(suggestion.destination, suggestion.draft, suggestion.chosen);
    const action = actions.find(
      (item) => item.id === spec.action || item.id === form
    );
    if (spec.action && !action) return 'denied';
    // Set up review is open with another repository chosen: the page keeps it
    // and offers the suggested one beside it.
    const setup = page('review-setup') as ReviewSetup | null;
    if (
      form === 'review.setup' &&
      setup?.suggest?.(suggestion.draft, suggestion.chosen)
    ) {
      stopFill();
      return 'opened';
    }
    // The form of this step is already open: its values go into it as it is.
    const open = openForm(form);
    if (open) {
      // Open for another object: what is in it belongs to that one.
      const object = open.dataset.agentObject;
      if (object && !Object.values(suggestion.chosen ?? {}).includes(object))
        return 'busy';
      fill();
      return 'opened';
    }
    if (action && form && LAUNCHED_FORMS.has(form)) {
      await this._launch(action.id, suggestion.draft.email);
      if (form === 'person.invite') {
        if (
          !location.pathname.startsWith('/console/people') ||
          new URL(location.href).searchParams.get('dialog') !== 'invite'
        )
          return 'failed';
      } else if (!(await mounted(() => openForm(form)))) return 'failed';
      fill();
      return 'opened';
    }
    if (form === 'review.setup') {
      const cache = currentConsoleSession()?.cache;
      if (!cache || cache.disposed) return 'failed';
      offerDraft('review.setup', cache, suggestion.draft);
    } else if (!form && !withinNavigation(spec.href, [...tree, ...foot]))
      return 'denied';
    const previous = router.location;
    await router.render(href, { history: 'push' });
    if (previous === router.location || location.pathname !== target.pathname) {
      clearDraft();
      return 'failed';
    }
    const host = form && FORM_HOSTS[form];
    if (host) {
      this._form?.abort();
      this._form = new AbortController();
      const { signal } = this._form;
      const view = await mounted(() => page(host) as FormHost | null);
      if (!view || signal.aborted || scope !== this._scope) return 'failed';
      await view.openConsoleForm({
        id: form,
        chosen: suggestion.chosen,
        fields: Object.keys(suggestion.draft),
        signal,
      });
      if (!(await mounted(() => openForm(form)))) return 'failed';
    }
    if (form) fill();
    return 'opened';
  }

  /** Reauthorize first, then hand the draft to the mounted host exactly once. */
  private _launch = async (id: string, email?: string): Promise<void> => {
    const scope = this._scope;
    const newSession = id === NEW_SESSION_ACTION.id;
    if (!scope || !this._newFrame) return;
    if (newSession) {
      if (!this._findSessions || !canStartRunnerSession(this._permissions))
        return;
    } else if (
      !this._forms(this._catalogue).findActions.some(
        (form) => form.id === id && !form.open
      )
    )
      return;
    this._form?.abort();
    this._form = new AbortController();
    const { signal } = this._form;
    const origin = location.href;
    try {
      // The runner picker belongs to Sessions, outside the Add catalogue.
      // Refresh its permission mask before handing off without any Find text.
      const [nav, catalogue] = await Promise.all([
        loadNavigation(),
        newSession ? undefined : this._refreshActions(),
        id === WORK_ACTIVITY.id ? this._checkActivityHome() : undefined,
      ]);
      if (signal.aborted || scope !== this._scope || origin !== location.href)
        return;
      if (!nav || (!newSession && !catalogue)) throw new Error('Unavailable');
      const action = newSession
        ? nav.children.sessions?.includes('sessions') &&
          this._findSessions &&
          canStartRunnerSession(this._permissions) &&
          NEW_SESSION_ACTION
        : this._forms(catalogue).findActions.find((form) => form.id === id);
      if (!action) {
        showToast(
          'This action is no longer available. Ask an admin about access.',
          'warning'
        );
        return;
      }
      if (id === WORK_ACTIVITY.id) {
        await import('../../components/fleet-map-launcher');
        if (
          signal.aborted ||
          scope !== this._scope ||
          origin !== location.href ||
          !this._operatorHome ||
          !this._activityAvailable()
        )
          return;
        this._activityOpen = true;
        await this.updateComplete;
        const overlay = this.renderRoot.querySelector('fleet-map-launcher');
        if (!signal.aborted && overlay) {
          const home =
            this.querySelector('briefing-view')?.shadowRoot?.querySelector(
              'fleet-map-launcher'
            );
          if (home) overlay.timeRange = home.timeRange;
          await overlay.show();
        }
        return;
      }
      const target = new URL(action.href, location.origin);
      if (newSession && location.pathname === target.pathname) {
        // Reopening Find on this list must keep its filters and scroll
        // position, without running a previous session query again.
        const collection =
          this.firstElementChild?.shadowRoot?.querySelector<SessionsCollection>(
            'sessions-collection'
          );
        if (collection) return collection.startSession();
      }
      const previous = router.location;
      await router.render(action.href, { history: 'push' });
      if (
        signal.aborted ||
        previous === router.location ||
        target.pathname !== location.pathname ||
        this._deniedPermissionForPath(target.pathname)
      )
        return;
      if (
        newSession ||
        id === 'flow.create' ||
        id === 'rule.create' ||
        id === 'role.assign' ||
        id === 'connection.signin'
      )
        return;
      // Controllers on freshly connected views share the profile read.
      const host = this.firstElementChild as FormHost | null;
      await getUserProfile();
      if (
        signal.aborted ||
        !host?.isConnected ||
        host !== this.firstElementChild ||
        target.pathname !== location.pathname ||
        scope !== this._scope
      )
        return;
      this._pendingFocusPath = null;
      await host.openConsoleForm({
        id,
        email: id === 'person.invite' ? email : undefined,
        signal,
      });
    } catch {
      if (!signal.aborted)
        showToast(
          id === WORK_ACTIVITY.id
            ? 'Could not open the work activity map. Try again.'
            : 'Could not open this form. Try again.',
          'warning'
        );
    }
  };

  private _findObjects(access: NavAccess): ObjectSearch | null {
    const nav = getNavigation();
    if (!this._scope || !nav) return null;
    const { children, scope } = nav;
    const kinds: SearchKind[] = [];
    if (children.agents?.includes('agents') && access.can(['view_agents']))
      kinds.push('agent');
    if (children.flows?.includes('flows') && access.can(['view_flows']))
      kinds.push('flow');
    if (children.people?.includes('members') && access.can(['view_users']))
      kinds.push('person');
    if (children.models?.includes('models') && access.can(['view_ai_models']))
      kinds.push('model');
    if (children.tools?.includes('tools') && access.can(['view_mcp_servers']))
      kinds.push('server');
    if (children.runs?.includes('runs') && access.can(['view_flows']))
      kinds.push('run', 'pull_request');
    return kinds.length
      ? (query, signal) => searchNames(scope, kinds, query, signal)
      : null;
  }

  /** Entering the new frame or a new scope reads the permitted tree once. */
  private _loadNavigation(): void {
    const cache = currentConsoleSession()?.cache;
    // A Classic boot did not need the new frame's account label.
    if (cache && !this._accountName && !this._labelPending && this._profile) {
      this._accountName = 'Account';
      this._memberships = null;
      void readFrameAccount(
        this._profile.account_id,
        hasCapability(this.features, 'multi_account')
      ).then(({ accountName, memberships }) => {
        if (!this.isConnected || cache !== currentConsoleSession()?.cache)
          return;
        this._memberships = memberships;
        this._accountName = accountName;
        this._retryMemberships();
      });
    }
    void loadNavigation()
      .catch(() => null)
      .then(() => {
        if (!this.isConnected || cache !== currentConsoleSession()?.cache)
          return;
        if (!getNavigation()) this._clearLaunchers();
        else this._refreshSession();
      });
  }

  /**
   * Decide whether this person still owes the product a plan choice.
   *
   * Two gates, in this order, and both have to be open before anything is
   * asked of the server:
   *
   * 1. The `billing` feature. Without the billing plugin this deployment
   *    sells nothing, so there is no plan to choose, no screen, and NO
   *    REQUEST. That is the OSS contract and it is asserted in the tests.
   * 2. The profile's `plan_choice_made`. False only for an account created
   *    after this shipped by somebody who did not pick a plan on the way in.
   *    Everybody else is settled here, for free, on a response the shell had
   *    already fetched.
   *
   * Only then does the billing plugin get the last word, because only it can
   * see a subscription row or whether this member may buy for the account.
   * Its refusals that write nothing down (a member who cannot buy, an account
   * already subscribed) are remembered by `getPlanChoice` for the tab, so
   * those cohorts ask once per page load and not once per route change. A
   * plugin that is simply unreachable is not remembered, so the question
   * heals itself when it comes back.
   */
  private _startPlanChoiceCheck(profile: UserProfile | null): void {
    if (this.features['billing'] !== true) return;
    if (profile?.plan_choice_made !== false) return;
    this._planChoiceEmail = profile.email;
    this._planChoice = 'checking';
    const version = this._identityVersion;
    void (async () => {
      const decision = await getPlanChoice();
      if (!this.isConnected || this._identityVersion !== version) return;
      this._planChoiceTrialDays = decision.trial_days;
      this._planChoice = decision.show ? 'required' : 'settled';
    })();
  }

  /**
   * The choice was made. Drop the screen and let the route underneath render.
   *
   * The router never moved, so whatever the person was going to see (the
   * overview, or a deep link such as the CLI consent page) is what appears.
   * The cached profile is dropped so the next read of it agrees with the
   * server rather than re-triggering this from a stale `false`.
   */
  private _handlePlanChoiceMade = () => {
    this._planChoice = 'settled';
    invalidateUserProfileCache();
  };

  private _canAccess(href: string): boolean {
    if (href === '/console/settings/device-fleet') return this._fleetAllowed;
    const required = NAV_PERMISSIONS[href];
    if (!required) {
      return true;
    }
    // Fail closed: until the profile has said what this person may see, or
    // when it could not be read, a gated link is hidden rather than shown
    // to someone who may lack the permission (01-12). The server still
    // enforces every page; this is about not advertising them.
    if (!this._permissionsLoaded || this._profileUnavailable) {
      return false;
    }
    return hasAnyPermission(this._permissions, required);
  }

  /**
   * The Policies page is enabled by default. Operators may hide it through
   * the `policies_console` feature flag; instance admins bypass that flag.
   * Normal `view_policies` permission still applies on top of that.
   */
  get canReadPolicies(): boolean {
    if (!this._featuresLoaded || !this._permissionsLoaded) {
      return false;
    }
    return (
      (this.features['policies_console'] === true || this._isSuperuser) &&
      this._canAccess('/console/policies')
    );
  }

  /** A hidden slot alone cannot prevent a light-DOM child from fetching. */
  get canReadAccessGrants(): boolean {
    return (
      this._permissionsLoaded &&
      !this._profileUnavailable &&
      hasAnyPermission(this._permissions, ['manage_users'])
    );
  }

  get canReadAccessDirectory(): boolean {
    return (
      this.canReadAccessGrants ||
      (this._newFrame &&
        this._permissionsLoaded &&
        !this._profileUnavailable &&
        this.features.user_management === true &&
        hasAnyPermission(this._permissions, ['manage_account', 'view_users']))
    );
  }

  /** The API verifies ownership. This link never authorizes a directory read. */
  get personalRequest(): ReturnType<typeof personalAccessRequest> {
    if (!this._newFrame || !this._permissionsLoaded || this._profileUnavailable)
      return null;
    return personalAccessRequest(new URLSearchParams(window.location.search));
  }

  private _deniedPermissionForPath(path: string): string | null {
    // Approval routes share the Tools component, but read the approval directory.
    const page = this._normalizePath(path);
    const normalized =
      page === '/console/inbox/approval-routes'
        ? '/console/approvals'
        : legacyConsolePath(page);
    if (
      normalized === '/console/settings/access-grants' &&
      !this.canReadAccessDirectory &&
      !this.personalRequest &&
      (window.location.search || window.location.hash)
    )
      return 'manage_users';
    // Flag-hidden Policies page: same permission-denied surface as an RBAC
    // block, so a direct URL never renders an empty shell.
    if (
      (normalized === '/console/policies' ||
        normalized.startsWith('/console/policies/')) &&
      !this.canReadPolicies
    ) {
      return 'view_policies';
    }
    // Every report recipient can manage their own email preference.
    if (
      normalized === '/console/governance' &&
      new URLSearchParams(window.location.search).get('unsubscribe') ===
        'weekly-report'
    )
      return null;
    // A decision-token link authorizes exactly one request, for somebody
    // who may not hold view_approvals at all (an escalation recipient). The
    // approval page falls back to the token itself, so the shell must not
    // refuse it first.
    const tokenLink =
      normalized.startsWith('/console/approval/') &&
      new URLSearchParams(window.location.search).has('token');
    for (const [href, required] of Object.entries(NAV_PERMISSIONS)) {
      if (tokenLink && href === '/console/approval') continue;
      if (
        normalized === href ||
        normalized.startsWith(`${href}/`) ||
        (href !== '/console' && normalized === href)
      ) {
        if (!hasAnyPermission(this._permissions, required)) {
          return required[0];
        }
      }
    }
    return null;
  }

  private _handleSidebarToggle = async () => {
    this._sidebarOpen = !this._sidebarOpen;
    // The mobile drawer overlays the page, so opening it moves focus in;
    // otherwise the next Tab lands behind the backdrop.
    if (this._sidebarOpen && this._isMobile) {
      await this.updateComplete;
      this.renderRoot.querySelector<HTMLElement>('.sidebar a[href]')?.focus();
    }
  };

  private _closeSidebar = () => {
    if (this._isMobile) {
      this._sidebarOpen = false;
    }
  };

  /** Close the mobile drawer and hand focus back to the toggle. */
  private _dismissDrawer = async () => {
    if (!this._isMobile || !this._sidebarOpen) return;
    this._sidebarOpen = false;
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('#console-nav-toggle')?.focus();
  };

  /**
   * The frame choice changed (this tab's person menu, or another tab). Only
   * the chrome changes: the routed child, its draft, focus and scroll stay.
   */
  private _handlePreferencesChanged = (change: PreferenceChange) => {
    if (!this._permissionsLoaded) return;
    const preferences = getConsolePreferences();
    // Classic access comes from the verified profile. An unavailable choice
    // drops the scoped cache without withdrawing that profile or its guards.
    if (!preferences.scope && change === 'preferences' && !this._newFrame) {
      this._refreshSession();
      return;
    }
    // Reset belongs to an identity change or a revocation. Neither is
    // a request to switch frames or pin a Sessions URL.
    if (!preferences.scope) {
      this._stopProfileReads();
      // Another tab can change scope without changing the login.
      this._scopeReset = true;
      this._forgetEntryOffsets();
      clearPendingAsk();
      this._applyProfile(null);
      this._refreshSession();
      this._ciSetupAvailable = false;
      return;
    }
    if (this._scopeReset) {
      this._scopeReset = false;
      if (localStorage.getItem('accessToken') && !this._profileDenied) {
        // The reload reads access from scratch, like an identity change, so
        // the new scope's revision must not start a second, racing recheck.
        this._accessRevision = '';
        this._retryProfile();
        return;
      }
    }
    const revision = getNavigation()?.permission_revision;
    if (revision && revision !== this._accessRevision) {
      const recheck = !!this._accessRevision;
      this._accessRevision = revision;
      if (recheck) {
        unifiedWebSocketManager.refreshPermissions();
        const previous = currentConsoleSession()?.cache;
        if (previous) {
          previous.permissionCheck = new Promise((resolve) => {
            this._finishRevision = (cache) => {
              previous.permissionCheck = undefined;
              resolve(cache);
            };
          });
          void this._retainFindFocus(previous.permissionCheck);
        }
        this._applyProfile(null);
        setConsoleSession(null);
        invalidateUserProfileCache();
        void this._recheckPermissions();
        return;
      }
    }
    const next = isNewConsole();
    if (next === this._newFrame) {
      // A scope, impersonation or revision change also lands here.
      this._refreshSession();
      return;
    }
    // The other frame renders different pages for the same entries.
    this._forgetEntryOffsets();
    // Some views update their filters with replaceState.
    this._currentPath = window.location.pathname;
    this._currentSearch = window.location.search;
    // A bare Sessions address has a different default in each frame.
    // Pin the open list before a switch so reloading keeps the same reader.
    if (change !== 'navigation' && this._currentPath === '/console/sessions') {
      const url = new URL(window.location.href);
      const conversations =
        this.firstElementChild?.localName === 'agent-sessions-view';
      if (next && conversations) url.searchParams.set('view', 'continue');
      if (!next) {
        // A cold visit can mount the conversation host before the frame
        // choice resolves. The old All sessions page needs the runtime host.
        const showConversations =
          url.searchParams.get('view') === 'continue' &&
          !url.searchParams.has('sessionId');
        if (!showConversations) url.pathname = '/console/runtime-sessions';
      }
      window.history.replaceState(window.history.state, '', url);
      this._currentPath = url.pathname;
      this._currentSearch = url.search;
    }
    this._newFrame = next;
    this._refreshSession();
    if (next) this._loadNavigation();
    // Build the page again: most read the frame only when they start, and
    // many draw another page for it at the same address. A navigation in
    // progress already builds its page, so never supersede it with the old URL.
    const page = framePageChange();
    if (change !== 'navigation' && page !== 'moves' && router.location) {
      // Disconnect New readers immediately, even while the Classic chunk
      // is in flight.
      const leaf = this.firstElementChild as
        (Element & { onBeforeLeave?: unknown }) | null;
      if (!next && (page === 'agreed' || !leaf?.onBeforeLeave)) leaf?.remove();
      void router.render(
        window.location.pathname +
          window.location.search +
          window.location.hash,
        { history: 'replace', rebuild: true, asked: page === 'agreed' }
      );
    } else if (this.firstElementChild instanceof LitElement)
      this.firstElementChild.requestUpdate();
    this._drawerOpen = false;
    this._navigationAnnouncement = next
      ? 'New console. Switch back from your person menu.'
      : 'Previous console. Try the new console from your person menu.';
    this._publishMainOffset();
  };

  /** Hide or show the sidebar or the rail, and remember it here. */
  private _toggleNavigation = (event: Event): void => {
    this._navHidden = !this._navHidden;
    saveNavigationHidden(this._navHidden);
    // The page reflows on every frame, so a very long one switches at once.
    this._navMoving = !tooMany([...this.children]);
    window.clearTimeout(this._navMotion);
    this._navMotion = window.setTimeout(() => {
      this._navMoving = false;
    }, MOTION.duration + 50);
    this._publishMainOffset();
    // Safari leaves focus where it was, which may be inside the hidden part.
    (event.currentTarget as HTMLElement).focus();
  };

  private _openDrawer = (event: Event) => {
    const detail = (event as CustomEvent<{ trigger?: HTMLElement }>).detail;
    this._drawerTrigger =
      (typeof detail === 'object' && detail?.trigger) ||
      (event.currentTarget as HTMLElement | null);
    this._drawerOpen = true;
  };

  private _closeDrawer = async () => {
    if (!this._drawerOpen) return;
    this._drawerOpen = false;
    await this.updateComplete;
    this._drawerTrigger?.focus();
    this._drawerTrigger = null;
  };

  private _findTrigger(bar: Element | null): HTMLButtonElement | undefined {
    const button = bar?.shadowRoot?.querySelector<HTMLButtonElement>(
      'button[aria-haspopup="dialog"]'
    );
    if (
      !button ||
      button.matches(':disabled, [aria-disabled=true], [hidden], [inert]') ||
      !button.checkVisibility({
        visibilityProperty: true,
        opacityProperty: true,
      })
    )
      return;
    return button;
  }

  /** A revision replaces both bars while the shell verifies the same reader. */
  private async _retainFindFocus(
    check: Promise<ConsoleReadCache | undefined>
  ): Promise<void> {
    const bar = this.shadowRoot!.activeElement;
    const name = bar?.localName;
    if (
      !this._newFrame ||
      (name !== 'console-find-dialog' && name !== 'console-bottom-bar') ||
      !this._findTrigger(bar)?.matches(':focus') ||
      this.renderRoot.querySelector('console-find-dialog')?.isOpen
    )
      return;

    const address = location.href;
    const revision = this._accessRevision;
    const controller = new AbortController();
    const options = { capture: true, signal: controller.signal };
    const cancel = (): void => controller.abort();
    // The temporary refusal focuses its own heading. Any other focus or
    // interaction wins, even if its target also leaves before the reply.
    window.addEventListener(
      'focusin',
      (event) => {
        const heading = this.renderRoot
          .querySelector('permission-denied[standalone]')
          ?.shadowRoot?.querySelector('h2');
        if (event.composedPath()[0] !== heading) cancel();
      },
      options
    );
    for (const type of [
      'keydown',
      'pointerdown',
      'click',
      'popstate',
      LOCATION_CHANGED,
    ])
      window.addEventListener(type, cancel, options);
    window.addEventListener('blur', cancel, { signal: controller.signal });

    try {
      const cache = await check;
      if (!cache || controller.signal.aborted) return;
      await this.updateComplete;
      const replacement = this.renderRoot.querySelector(name);
      await replacement?.updateComplete;
      if (
        controller.signal.aborted ||
        !this.isConnected ||
        !this._newFrame ||
        this._accessRevision !== revision ||
        currentConsoleSession()?.cache !== cache ||
        location.href !== address ||
        document.activeElement !== document.body ||
        this.renderRoot.querySelector('permission-denied') ||
        this.renderRoot.querySelector('console-find-dialog')?.isOpen
      )
        return;
      // Focusing the dialog host would open it.
      this._findTrigger(replacement)?.focus({ preventScroll: true });
    } finally {
      cancel();
    }
  }

  private _openFind = async (event?: Event) => {
    const trigger = (event as CustomEvent<{ trigger?: HTMLElement }>)?.detail
      ?.trigger;
    await this.updateComplete;
    await this.renderRoot
      .querySelector('console-find-dialog')
      ?.open(trigger ?? null);
  };

  /**
   * Once the first page has settled, fetch the code of the other main pages
   * this person may open. Their data waits for intent.
   */
  private _loadPages(): void {
    if (this._cancelPages) return;
    let stop: (() => void) | undefined;
    const cancel = whenQuiet(() => {
      stop = loadWhenIdle(
        MAIN_PAGES.filter((path) => this._canAccess(path)).map(
          (path) => () => warmDestination(path)
        )
      );
    });
    this._cancelPages = () => {
      cancel();
      stop?.();
    };
  }

  /** Reads the first page of a permitted list while a person rests on it. */
  private readonly _warmer = new LinkWarmer();
  private readonly _warmLink = (href: string | null): void =>
    href === null ? this._warmer.leave() : this._warmer.rest(href);

  /** What the new frame may show, from the same reads as the old one. */
  private _navAccess(): NavAccess {
    return {
      can: (permissions) =>
        this._permissionsLoaded &&
        !this._profileUnavailable &&
        hasAnyPermission(this._permissions, [...permissions]),
      feature: (name) => this.features[name] === true,
      capability: (name) =>
        hasCapability(
          this.features,
          name as Parameters<typeof hasCapability>[1]
        ),
      fleetAllowed: this._fleetAllowed,
      superuser: this._isSuperuser,
      ciSetup: this._ciSetupAvailable && !this._profileUnavailable,
    };
  }

  /**
   * Called once per navigation of the outlet, after the router attached the
   * page. In the new frame the page (never the shell) cross-fades in with
   * the shared navigation motion; reduced motion switches instantly. A page
   * that animates its own skeleton or sheet body is left alone.
   */
  protected outletTransitionHook(path: string): void {
    this._cancelOutletMotion?.();
    this._cancelOutletMotion = undefined;
    // A transform makes the page the containing block for fixed dialogs.
    // Never replay the entrance on a query change or animate under a modal.
    if (
      !this._newFrame ||
      path === this._scrolledPath ||
      new URLSearchParams(this._currentSearch).has('dialog')
    )
      return;
    const page = this.firstElementChild as
      (HTMLElement & { location?: { transitionStart?: number } }) | null;
    if (!page || page.localName === 'flows-view') return;
    if ('handlesConsoleEntry' in page && page.handlesConsoleEntry) return;
    this._cancelOutletMotion = enterConsolePage(
      page,
      page.location?.transitionStart
    );
  }

  /**
   * The outlet placeholder while the profile and features that gate the page
   * are still loading. The new frame draws the page's own static skeleton
   * where the route declares one; everything else keeps route-loading.
   */
  protected outletSkeletonHook(): TemplateResult {
    const path = legacyConsolePath(this._currentPath);
    if (
      this._newFrame &&
      (path === '/console/flows/proposals' ||
        path === '/console/settings/flows')
    ) {
      return html`<console-route-skeleton
        .shape=${decisionRoute(path.endsWith('/proposals'), this._permissions ?? null)}
      ></console-route-skeleton>`;
    }
    if (
      this._newFrame &&
      sessionsPath(this._currentPath) &&
      !new URLSearchParams(this._currentSearch).has('sessionId')
    )
      return html`<console-route-skeleton
        .shape=${sessionsShape}
      ></console-route-skeleton>`;
    if (
      this._newFrame &&
      legacyConsolePath(this._currentPath) === '/console/flows'
    ) {
      return html`<console-route-skeleton
        .shape=${flowsRoute({ permissions: this._permissions ?? null })}
      ></console-route-skeleton>`;
    }
    return html`<route-loading></route-loading>`;
  }

  private _handleKeydown = (event: KeyboardEvent) => {
    if (
      (event.metaKey || event.ctrlKey) &&
      event.key.toLowerCase() === 'k' &&
      this._newFrame &&
      !this._windowMode
    ) {
      event.preventDefault();
      void this._openFind();
      return;
    }
    if (event.key === 'Escape' && this._drawerOpen) {
      event.preventDefault();
      void this._closeDrawer();
      return;
    }
    if (event.key === 'Escape' && this._isMobile && this._sidebarOpen) {
      event.preventDefault();
      void this._dismissDrawer();
    }
  };

  /**
   * "Skip to content": move focus to the content area. The target lives in
   * this shadow root, which a fragment link cannot reach, so the click is
   * handled here instead of by the browser.
   */
  private _skipToContent = (event: Event) => {
    event.preventDefault();
    const main = this.renderRoot.querySelector<HTMLElement>('#console-main');
    main?.focus();
  };

  @state() private _navigationAnnouncement = '';
  private _lastNavigationPath = window.location.pathname;
  private _findTarget?: { href: string; scope: string };
  private _pendingFocusPath: string | null = null;
  private _initialListFocus = false;

  /** A delayed heading must not take Enter away from a newly focused link. */
  private _onBarFocus = (): void => {
    this._pendingFocusPath = null;
  };

  private _focusedHeading: HTMLElement | null = null;
  private _focusedPath = '';
  private _handleHeadingReady = () => {
    if (
      !this._pendingFocusPath &&
      this._focusedHeading &&
      !this._focusedHeading.isConnected &&
      this._focusedPath === window.location.pathname
    ) {
      let active = document.activeElement;
      while (active?.shadowRoot?.activeElement)
        active = active.shadowRoot.activeElement;
      if (
        active === document.body ||
        active === this.firstElementChild ||
        active?.matches('lit-app, console-shell')
      )
        this._pendingFocusPath = this._focusedPath;
    }
    void this._focusNewView();
  };

  private async _focusNewView(): Promise<void> {
    if (
      !this._pendingFocusPath ||
      this._pendingFocusPath !== window.location.pathname
    )
      return;
    await this.updateComplete;
    if (!this.isConnected || !this._pendingFocusPath) return;
    const view = this.firstElementChild as
      (HTMLElement & { updateComplete?: Promise<unknown> }) | null;
    if (view?.updateComplete) await view.updateComplete;
    await new Promise<void>((resolve) =>
      requestAnimationFrame(() => resolve())
    );
    if (
      !this._pendingFocusPath ||
      this._pendingFocusPath !== window.location.pathname
    )
      return;
    const find = (root: Element | DocumentFragment): HTMLElement | null => {
      if (
        root instanceof Element &&
        (root.tagName === 'VIEW-HEADER' ||
          root.tagName === 'WORK-CASE' ||
          root.tagName === 'CONSOLE-ROUTE-SKELETON')
      ) {
        return root.shadowRoot?.querySelector<HTMLElement>('h1') ?? null;
      }
      // Trackers, a tracker and Set up review render their own title in the
      // new frame.
      if (
        this._newFrame &&
        root instanceof Element &&
        !view?.shadowRoot?.activeElement &&
        (root.tagName === 'TRACKER-WORK' || root.tagName === 'REVIEW-SETUP')
      )
        return (
          root.shadowRoot?.querySelector<HTMLElement>(
            'header h1, #review-title'
          ) ?? null
        );
      // An agent or device page renders its own title in the new frame.
      // Keep a row, composer or dialog the page has already focused.
      if (
        this._newFrame &&
        !view?.shadowRoot?.activeElement &&
        root instanceof HTMLElement &&
        root.matches('h1[data-agent-heading], h1[data-device-heading]')
      )
        return root;
      // An extension definition sits one host deeper and keeps its routed
      // host when only the identity changes, so the old title may still hold
      // focus. The check below keeps any other control the page focused.
      if (
        this._newFrame &&
        root instanceof HTMLElement &&
        root.matches('h1[data-extension-heading]')
      )
        return root;
      // These two hosts render native titles. Keep any row or dialog the
      // leaf has already focused, including a restored history anchor.
      if (
        this._newFrame &&
        view?.matches('tools-view, flow-view') &&
        !view.shadowRoot?.activeElement &&
        root instanceof HTMLElement &&
        root.matches('.flow-page .flow-head h1, .page > header h1')
      )
        return root;
      for (const child of root.children) {
        const heading =
          (child.shadowRoot && find(child.shadowRoot)) || find(child);
        if (heading) return heading;
      }
      return null;
    };
    if (this.renderRoot.querySelector('permission-denied')) {
      this._pendingFocusPath = null;
      return;
    }
    // Home can finish its first render while the previous denial still
    // owns the outlet. Recover its heading only if focus was lost.
    const heading =
      view?.matches('briefing-view') && document.activeElement === document.body
        ? view.shadowRoot?.querySelector('h1')
        : find(this);
    if (!heading) return; // A loading view will emit heading-ready after it renders.
    // A late skeleton title never takes a control the person or a Back
    // restore has already focused inside the page.
    const late =
      (heading.getRootNode() as ShadowRoot).host?.localName ===
        'console-route-skeleton' ||
      heading.matches(
        '[data-agent-heading], [data-device-heading], [data-extension-heading]'
      );
    let active: Element | null = late ? document.activeElement : null;
    while (active?.shadowRoot?.activeElement)
      active = active.shadowRoot.activeElement;
    let node: Node | null =
      active && active !== view && !active.matches('h1') ? active : null;
    while (node && node !== view)
      node = node.parentNode ?? (node as ShadowRoot).host ?? null;
    if (view && node === view) {
      this._pendingFocusPath = null;
      return;
    }
    if (this._initialListFocus) {
      this._initialListFocus = false;
      if (!this._newFrame || document.activeElement !== document.body) {
        this._pendingFocusPath = null;
        return;
      }
    }
    focusConsoleHeading(heading);
    this._focusedHeading = heading;
    this._focusedPath = this._pendingFocusPath;
    this._navigationAnnouncement = `${heading.textContent?.trim() || 'Page'} page.`;
    this._pendingFocusPath = null;
  }

  /**
   * The router visits the reused shell before it can replace the child with
   * a skeleton and clamp the port. Back and Forward have already moved the
   * history entry here. An ordinary push will move it only at commit.
   */
  onBeforeEnter(): void {
    this._withdrawnUrl = undefined;
    if (!this.isConnected || !this._newFrame) return;
    if (!this._pendingEntry) this._rememberEntryOffset();
    this._pendingEntry = scrollEntryKey();
    markHistoryTraversal(this._pendingEntry !== this._scrollKey);
  }

  private _handleLocationChanged = (event?: Event) => {
    const pop = event?.type === 'popstate';
    const key = scrollEntryKey();
    // A warm route can commit inside the router's earlier popstate listener.
    // A cancelled traversal can also return to the still-mounted entry.
    if (this._newFrame && pop && event.isTrusted && key === this._scrollKey) {
      this._pendingEntry = undefined;
      markHistoryTraversal(false);
      return;
    }
    this._activityOpen = false;
    this._fullBleed = false;
    // A popstate can still be cancelled. Wait for the router to commit it.
    if (!this._newFrame || !pop) {
      this._currentPath = window.location.pathname;
      this._currentSearch = window.location.search;
    }
    this._drawerOpen = false;
    this.outletTransitionHook(this._currentPath);
    this._windowMode = isWindowChromeRequested(window.location.search);
    this._publishMainOffset();
    markHistoryTraversal(pop);
    // A popstate can also arrive before the router enters the shell.
    if (this._newFrame && !this._pendingEntry) this._rememberEntryOffset();
    if (pop) {
      this._pendingEntry = key;
      return;
    }
    const traversing = this._newFrame
      ? this._pendingEntry === key && key !== this._scrollKey
      : this._pendingEntry !== undefined;
    this._pendingEntry = undefined;
    // The shell is reused across child routes and `.main-content` is the
    // scroll port, so the router's window.scrollTo does nothing here: a new
    // page opened at the scroll offset of the last one. Back and forward
    // keep their place, like the router does for the window.
    const path = window.location.pathname;
    if (path !== this._scrolledPath) {
      if (!traversing) {
        const main = this.renderRoot?.querySelector('.main-content');
        if (main) main.scrollTop = 0;
      }
      this._scrolledPath = path;
    }
    if (this._newFrame && traversing)
      this._restoreEntryOffset(this._entryOffsets.get(key));
    this._scrollKey = key;
    // On phones the Find trigger is in the bottom bar. Match the committed
    // target even if the same reader was reused and only sessionId changed.
    const target = this._findTarget;
    const fromFind =
      target?.href === path + location.search + location.hash &&
      target.scope === this._scope;
    this._findTarget = undefined;
    if (
      fromFind &&
      this._newFrame &&
      this.firstElementChild?.localName === 'runtime-sessions-view' &&
      new URLSearchParams(location.search).has('sessionId')
    ) {
      this._lastNavigationPath = path;
      this._pendingFocusPath = null;
      const reader = this
        .firstElementChild as import('./runtime-sessions-view').RuntimeSessionsView;
      void reader.focusSelectedDetail();
      return;
    }
    if (path !== this._lastNavigationPath || fromFind) {
      this._initialListFocus = false;
      this._lastNavigationPath = path;
      this._pendingFocusPath = path;
      void this._focusNewView();
    }
  };

  /**
   * Offsets belong to one person, scope and frame. Losing any of them, or
   * leaving the page, ends a pending restore and forgets every entry.
   */
  private _forgetEntryOffsets(): void {
    this._stopOffsetRestore?.();
    this._pendingEntry = undefined;
    this._entryOffsets.clear();
  }

  private _rememberEntryOffset(): void {
    this._stopOffsetRestore?.();
    const main = this.renderRoot?.querySelector('.main-content');
    if (!main) return;
    this._entryOffsets.delete(this._scrollKey);
    this._entryOffsets.set(this._scrollKey, main.scrollTop);
    while (this._entryOffsets.size > 50)
      this._entryOffsets.delete(this._entryOffsets.keys().next().value!);
  }

  /**
   * Back and Forward return an entry to the offset it was left at. Without
   * this the port kept the previous page's offset, so a short detail reached
   * by Forward from a long list opened clamped to its bottom. The target can
   * need a moment to render, so retry briefly; any user movement wins.
   * Pages that restore their own anchor (lists) set the same offset later.
   */
  private _restoreEntryOffset(top: number | undefined): void {
    if (top === undefined) return;
    const root = this.renderRoot;
    const restore = (): boolean => {
      const main = root.querySelector('.main-content');
      if (!main) return false;
      main.scrollTop = top;
      return Math.abs(main.scrollTop - top) <= 1;
    };
    // A cached view can still shift a nonzero offset during first layout.
    // Check once after layout even when the initial assignment succeeded.
    if (restore() && top === 0) return;
    let frame = 0;
    const deadline = performance.now() + 1500;
    const inputs = ['wheel', 'touchstart', 'keydown', 'pointerdown'];
    const stop = (): void => {
      cancelAnimationFrame(frame);
      for (const type of inputs) root.removeEventListener(type, stop, true);
      if (this._stopOffsetRestore === stop) this._stopOffsetRestore = undefined;
    };
    const step = (): void => {
      if (performance.now() > deadline || restore()) stop();
      else frame = requestAnimationFrame(step);
    };
    for (const type of inputs)
      root.addEventListener(type, stop, { capture: true, passive: true });
    this._stopOffsetRestore = stop;
    frame = requestAnimationFrame(step);
  }

  private _handleNavClick = (e: Event) => {
    const anchor = e.currentTarget as HTMLAnchorElement;
    if (anchor.href) {
      this._currentPath = new URL(anchor.href).pathname;
    }
    this._closeSidebar();
  };

  /** The header owns the read, the current page and all navigation share it. */
  private _handleWaiting = (event: CustomEvent<number | undefined>): void => {
    const session = currentConsoleSession();
    if (!session?.enabled || session.waiting === event.detail) return;
    session.waiting = event.detail ?? undefined;
    this.requestUpdate();
    if (this.firstElementChild instanceof LitElement)
      this.firstElementChild.requestUpdate();
  };

  /** Notices never inflate the Inbox badge: it counts decisions only. */
  private get _newFrameBadge(): number {
    if (!this._waitingKnown) return getRememberedBadge()?.waiting ?? 0;
    return this._pendingDecisions ?? this._pendingApprovalsCount;
  }

  private get _newFramePartial(): boolean {
    return this._waitingKnown
      ? this._partialInbox
      : (getRememberedBadge()?.partial ?? false);
  }

  /** An old number is for the wait only. Without an answer it goes. */
  private _countFailed = (): void => {
    if (this._waitingKnown) return;
    forgetBadge();
    this.requestUpdate();
  };

  private _handlePendingApprovals = (event: Event) => {
    this._partialInbox = event instanceof InboxCountEvent && event.partial;
    this._pendingApprovalsCount = (event as CustomEvent<number>).detail ?? 0;
    this._pendingDecisions =
      event instanceof InboxCountEvent ? event.decisions : undefined;
    if (event instanceof InboxCountEvent) {
      this._waitingKnown = event.known;
      // A count dropped with this person's access takes its last number along.
      if (!event.known) forgetBadge();
      else
        rememberBadge({
          waiting: this._newFrameBadge,
          partial: this._partialInbox,
        });
    } else this._waitingKnown = true;
    if (this._newFrame) this.requestUpdate();
  };

  private _normalizePath(path: string): string {
    if (path.length > 1 && path.endsWith('/')) {
      return path.slice(0, -1);
    }
    return path;
  }

  private _isNavActive(href: string, exact = false): boolean {
    // The old frame keeps its active link on the new path of the same page.
    if (
      this._normalizePath(this._currentPath) ===
      '/console/inbox/approval-routes'
    )
      return href === '/console/approvals';
    const current = legacyConsolePath(this._normalizePath(this._currentPath));
    const target = this._normalizePath(href);
    // A Talk page continues a conversation: it belongs to Sessions, the
    // conversations home, not to the agent it happens to address.
    if (/^\/console\/agents\/[^/]+\/talk$/.test(current)) {
      return target === '/console/runtime-sessions';
    }
    if (current === '/console/sessions')
      return target === '/console/runtime-sessions';
    if (exact) {
      return current === target;
    }
    return [target, ...(NAV_ALIASES[target] ?? [])].some(
      (prefix) => current === prefix || current.startsWith(`${prefix}/`)
    );
  }

  private _isSettingsActive(): boolean {
    return (
      this._isNavActive('/console/settings') &&
      !this._isNavActive('/console/settings/emergency') &&
      !this._isNavActive('/console/settings/records')
    );
  }

  /**
   * One labelled block of the Settings menu. The label renders only when at
   * least one of its links survives the edition and permission gates, so a
   * deployment never shows a heading over nothing.
   */
  private _renderNavGroup(
    label: string,
    links: ReadonlyArray<unknown>
  ): TemplateResult | typeof nothing {
    const visible = links.filter((link) => link !== nothing);
    if (visible.length === 0) return nothing;
    return html`<li class="nav-group-label">${label}</li>
      ${visible}`;
  }

  /** True when any Audit child is visible for this user/edition. */
  private _hasAuditSection(): boolean {
    return (
      this._canAccess('/console/approvals') ||
      this._canAccess('/console/runtime-sessions') ||
      this._canShowAuditEvents() ||
      this._canShowWeeklyReview() ||
      this._canAccess('/console/delivery-reports') ||
      this._canAccess('/console/artifacts') ||
      this._canAccess('/console/settings/records')
    );
  }

  private _canShowAuditEvents(): boolean {
    return this._canAccess('/console/audit');
  }

  /**
   * The Preloop Enterprise weekly governance review. Only the plugin
   * advertises `governance_review`, so the OSS edition never shows it.
   */
  private _canShowWeeklyReview(): boolean {
    return (
      hasCapability(this.features, 'governance_review') &&
      this._canAccess('/console/governance')
    );
  }

  private _isAuditActive(): boolean {
    return (
      this._isNavActive('/console/governance') ||
      this._isNavActive('/console/delivery-reports') ||
      this._isNavActive('/console/approvals') ||
      this._isNavActive('/console/audit') ||
      this._isNavActive('/console/artifacts') ||
      this._isNavActive('/console/settings/records')
    );
  }

  private _renderNavLink(
    href: string,
    content: TemplateResult,
    exact = false
  ): TemplateResult | typeof nothing {
    if (!this._canAccess(href)) {
      return nothing;
    }
    const active = this._isNavActive(href, exact);
    return html`
      <li>
        <a
          href=${href}
          class="sidebar-link ${active ? 'active' : ''}"
          aria-current=${active ? 'page' : nothing}
          @click=${this._handleNavClick}
        >
          ${content}
        </a>
      </li>
    `;
  }

  /** Shared with the routed page header. No extra profile or feature reads. */
  get pageNavigation(): ConsolePage | undefined {
    if (
      !this._newFrame ||
      this._windowMode ||
      !this._permissionsLoaded ||
      !this._featuresLoaded
    )
      return;
    return consolePage(
      this._currentPath,
      this._currentSearch,
      this._navAccess()
    );
  }

  updated(changedProperties: Map<string, unknown>) {
    super.updated?.(changedProperties);
    if (
      [
        '_newFrame',
        '_currentPath',
        '_currentSearch',
        '_windowMode',
        '_permissionsLoaded',
        '_featuresLoaded',
        '_permissions',
        'features',
        '_ciSetupAvailable',
      ].some((key) => changedProperties.has(key))
    ) {
      this.dispatchEvent(new Event('console-page-changed'));
    }
    if (
      changedProperties.has('_sidebarOpen') ||
      changedProperties.has('_isMobile')
    ) {
      document.body.style.overflow =
        this._sidebarOpen && this._isMobile ? 'hidden' : '';
      this._publishMainOffset();
    }
  }

  /**
   * How far the content area starts from the left of the window: the
   * sidebar's width when it takes space (desktop, open), zero when it is
   * hidden or overlaid on top of the page (mobile). Custom properties
   * inherit through shadow roots, so every dialog in every view can centre
   * itself on the content area by reading this one value.
   */
  private _publishMainOffset() {
    if (this._newFrame) {
      const px =
        this._windowMode || this._navHidden
          ? 0
          : newFrameOffset(window.innerWidth);
      this.style.setProperty('--console-main-offset', `${px}px`);
      return;
    }
    const offset =
      this._sidebarOpen && !this._isMobile && !this._windowMode
        ? `${SIDEBAR_WIDTH_PX}px`
        : '0px';
    this.style.setProperty('--console-main-offset', offset);
  }

  /**
   * Confirm the person's access before another page is built. The read
   * usually started when the pointer reached the link. Without an answer in
   * time the page is read anew.
   */
  private _beforePage = (): Promise<void> | undefined => {
    const check = confirmAccess();
    const cache = currentConsoleSession()?.cache;
    if (!check || !cache) return undefined;
    let timer: number | undefined;
    const late = new Promise<void>((resolve) => {
      timer = window.setTimeout(() => {
        cache.dropSaved();
        resolve();
      }, ACCESS_PATIENCE_MS);
    });
    return Promise.race([check, late]).finally(() =>
      window.clearTimeout(timer)
    );
  };

  private _aheadOfPage = (event: Event): void => {
    const link = event
      .composedPath()
      .find((node) => (node as Element).localName === 'a');
    if (
      link &&
      (link as HTMLAnchorElement).pathname?.startsWith('/console') &&
      (link as HTMLAnchorElement).pathname !== location.pathname
    )
      void confirmAccess();
  };

  disconnectedCallback() {
    if (router.beforePage === this._beforePage) router.beforePage = undefined;
    this.removeEventListener('pointerover', this._aheadOfPage);
    this.removeEventListener('pointerdown', this._aheadOfPage);
    window.clearTimeout(this._navMotion);
    window.clearTimeout(this._membershipRetry);
    this._navMoving = false;
    closeOverviewShell();
    this._warmer.leave();
    this._cancelPages?.();
    this._cancelPages = undefined;
    document.body.style.overflow = '';
    window.removeEventListener(
      'show-upgrade-modal',
      this._handleShowUpgradeModal
    );
    window.removeEventListener('show-toast', this._handleShowToast);
    window.removeEventListener(
      SUGGESTION_OPEN_EVENT,
      this._agentOpen as EventListener
    );
    clearDraft();
    this.removeEventListener('keydown', this._handleKeydown);
    this.removeEventListener(
      'console-view-heading-ready',
      this._handleHeadingReady
    );
    this.removeEventListener('console-view-updated', this._handleHeadingReady);
    this.removeEventListener(
      'console-lane-add',
      this._laneAdd as EventListener
    );
    this.removeEventListener(
      'console-launch',
      this._laneLaunch as EventListener
    );
    window.removeEventListener(LOCATION_CHANGED, this._handleLocationChanged);
    window.removeEventListener('popstate', this._handleLocationChanged);
    this._forgetEntryOffsets();
    window.removeEventListener('resize', this._onResize);
    this._phoneMap.removeEventListener('change', this._mapWidthChanged);
    this._identityVersion++;
    this._stopProfileReads();
    this._cancelCiSetup?.();
    window.removeEventListener('auth-change', this._identityChanged);
    this._unsubscribePreferences?.();
    this._cancelOutletMotion?.();
    endConsoleSession();
    void setConsoleFramesAvailable(false);
    window.removeEventListener(
      PENDING_APPROVALS_EVENT,
      this._handlePendingApprovals
    );
    this._mediaQuery?.removeEventListener('change', this._mediaQueryHandler!);
    super.disconnectedCallback();
  }

  render() {
    if (!this._permissionsLoaded && !this._featuresLoaded)
      return html`<route-loading standalone aria-busy="true"></route-loading>`;
    if (this._profileUnavailable && !this._profile) {
      if (this._choiceUnavailable) {
        const classic = new URL(location.href);
        classic.searchParams.set('ui', 'classic');
        return html`<permission-denied
          standalone
          focus-heading
          title="Console preference unavailable"
          .message=${
            this._openNewFailed
              ? 'The new console could not load either. Try again or open the classic console.'
              : 'We couldn’t load your console choice. Try again, or open either console for this visit. Your saved choice stays as it is.'
          }
          .retry=${this._retryProfile}
          ><sl-button
            slot="recovery"
            ?loading=${this._openingNew}
            @click=${this._openNew}
            >Open the new console</sl-button
          ><a href=${classic.href} slot="recovery" router-ignore
            >Open the classic console</a
          ></permission-denied
        >`;
      }
      if (
        this._newFrame &&
        this._finishRevision &&
        /^\/console\/start\/?$/.test(this._currentPath)
      )
        return html`<p class="console-page meta" role="status">
          Checking access…
        </p>`;
      return html`<permission-denied
        standalone
        focus-heading
        .title=${this._profileDenied ? 'Permission required' : 'Navigation could not load'}
        .message=${
          this._profileDenied
            ? 'You don’t have access to this console. Ask an account admin for access.'
            : 'We couldn’t verify your access. Check your connection and try again.'
        }
        .retry=${this._retryProfile}
      ></permission-denied>`;
    }
    // The plan choice replaces the console outright: no sidebar, no header,
    // no banners, no routed view underneath it. The route is untouched, so
    // answering reveals whatever the person was on their way to, including a
    // deep link such as the CLI consent page. `checking` renders it too (the
    // screen shows its own spinner), because painting the console and then
    // pulling it away one request later is worse than waiting.
    if (this._planChoice !== 'settled') {
      return html`
        <plan-choice-screen
          .trialDays=${this._planChoiceTrialDays}
          .email=${this._planChoiceEmail}
          .checking=${this._planChoice === 'checking'}
          @plan-choice-made=${this._handlePlanChoiceMade}
        ></plan-choice-screen>
      `;
    }

    return html`
      ${
        this._newFrame && this._activityOpen && this._profile
          ? html`<fleet-map-launcher
              activity
              standalone
              user-id=${this._profile.id}
              ?instance-admin=${this._isSuperuser}
              @activity-closed=${() => {
                this._activityOpen = false;
              }}
            ></fleet-map-launcher>`
          : nothing
      }
      <sl-dialog id="upgrade-modal" label="Upgrade Your Plan">
        ${
          this._upgradeFeature
            ? html`${premiumFeatureLabel(this._upgradeFeature)} is a paid
              feature. The plan page shows the cheapest plan that includes it,
              next to the plan you are on now.`
            : html`This feature is not included in your current plan. The plan
              page shows what each plan includes, next to the plan you are on
              now.`
        }
        <sl-button
          slot="footer"
          data-testid="upgrade-view-plans"
          @click=${this._viewPlans}
        >
          View plans
        </sl-button>
        <sl-button
          slot="footer"
          variant="primary"
          data-testid="upgrade-now"
          @click=${this._upgradeNow}
        >
          Upgrade now
        </sl-button>
      </sl-dialog>

      <global-notice></global-notice>

      ${
        this._windowMode
          ? nothing
          : html`<a
              class="skip-link"
              href="#console-main"
              router-ignore
              ?inert=${this._newFrame && this._drawerOpen}
              @click=${this._skipToContent}
              >Skip to content</a
            >`
      }

      <span
        class="route-announcement"
        role="status"
        aria-live="polite"
        aria-atomic="true"
        >${this._navigationAnnouncement}</span
      >
      <div
        class=${classMap({
          'console-container': true,
          'frame-new': this._newFrame,
          'nav-moving': this._newFrame && this._navMoving,
        })}
        ?hidden=${this._profileUnavailable}
      >
        ${
          this._windowMode
            ? nothing
            : this._newFrame
              ? this._renderNewNavigation()
              : html`<div class="sidebar-wrapper">
                  <div
                    class="sidebar-backdrop ${this._sidebarOpen ? 'visible' : ''}"
                    @click=${this._dismissDrawer}
                    aria-hidden="true"
                  ></div>
                  <!-- Hidden means out of the tab order too: a collapsed
                     sidebar (desktop) or a closed drawer (mobile) is inert,
                     so focus never lands on a link nobody can see. -->
                  <nav
                    id="console-nav"
                    class="sidebar ${this._sidebarOpen ? 'open' : 'closed'}"
                    aria-label="Console navigation"
                    ?inert=${!this._sidebarOpen}
                  >
                    <div class="logo">
                      <a href="/console" @click=${this._closeSidebar}
                        ><logo-component></logo-component
                      ></a>
                    </div>
                    <ul class="nav-list">
                      ${this._renderNavLink(
                        '/console',
                        html`
                          <span class="nav-row">
                            <sl-icon name="house" slot="prefix"></sl-icon>
                            <span class="sidebar-label">Overview</span>
                          </span>
                        `,
                        true
                      )}
                      ${this._renderNavLink(
                        '/console/agents',
                        html`
                          <span class="nav-row">
                            <sl-icon name="robot" slot="prefix"></sl-icon>
                            <span class="sidebar-label">Agents</span>
                          </span>
                        `
                      )}
                      ${
                        this._canAccess('/console/runtime-sessions')
                          ? this._renderNavLink(
                              '/console/runtime-sessions',
                              html`
                                <span class="nav-row">
                                  <sl-icon
                                    name="chat-left-text"
                                    slot="prefix"
                                  ></sl-icon>
                                  <span class="sidebar-label">Sessions</span>
                                </span>
                              `
                            )
                          : nothing
                      }
                      ${this._renderNavLink(
                        '/console/flows',
                        html`
                          <span class="nav-row">
                            <sl-icon
                              src="/images/flow.svg"
                              slot="prefix"
                            ></sl-icon>
                            <span class="sidebar-label">Flows</span>
                          </span>
                        `
                      )}
                      ${this._renderNavLink(
                        '/console/ai-models',
                        html`
                          <span class="nav-row">
                            <sl-icon name="cpu" slot="prefix"></sl-icon>
                            <span class="sidebar-label">Models</span>
                          </span>
                        `
                      )}
                      ${this._renderNavLink(
                        '/console/tools',
                        html`
                          <span class="nav-row">
                            <sl-icon name="tools" slot="prefix"></sl-icon>
                            <span class="sidebar-label">Tools</span>
                          </span>
                        `
                      )}
                      ${
                        this.canReadPolicies
                          ? this._renderNavLink(
                              '/console/policies',
                              html`
                                <span class="nav-row">
                                  <sl-icon
                                    name="shield-lock"
                                    slot="prefix"
                                  ></sl-icon>
                                  <span class="sidebar-label">Rules</span>
                                </span>
                              `
                            )
                          : nothing
                      }
                      ${this._renderNavLink(
                        '/console/trackers',
                        html`
                          <span class="nav-row">
                            <sl-icon
                              src="/images/git.svg"
                              slot="prefix"
                            ></sl-icon>
                            <span class="sidebar-label">Trackers</span>
                          </span>
                        `
                      )}
                      ${
                        this._canAccess('/console/cost/spend') ||
                        this._canAccess('/console/cost/gateway')
                          ? html`
                              <li class="nav-section-item">
                                <details
                                  class="nav-section"
                                  ?open=${this._isNavActive('/console/cost')}
                                >
                                  <summary>
                                    <sl-icon name="cash-coin"></sl-icon>
                                    <span class="sidebar-label">Cost</span>
                                  </summary>
                                  <ul class="nav-list">
                                    ${this._renderNavLink(
                                      '/console/cost/spend',
                                      html`<span
                                        class="nav-row"
                                        title="What did we pay, and for which agents, models and people?"
                                        >Spend</span
                                      >`
                                    )}
                                    ${this._renderNavLink(
                                      '/console/cost/gateway',
                                      html`<span
                                        class="nav-row"
                                        title="How much traffic went through the gateway, and how close is it to the rate limits?"
                                        >Gateway traffic</span
                                      >`
                                    )}
                                  </ul>
                                </details>
                              </li>
                            `
                          : nothing
                      }
                      ${
                        this._hasAuditSection()
                          ? html`
                              <li class="nav-section-item">
                                <details
                                  class="nav-section"
                                  ?open=${this._isAuditActive()}
                                >
                                  <summary>
                                    <sl-icon name="journal-text"></sl-icon>
                                    <span class="sidebar-label">Audit</span>
                                    ${
                                      // The Approvals badge sits inside the
                                      // group, so a closed group repeats the
                                      // count on its header.
                                      this._pendingApprovalsCount > 0 &&
                                      this._canAccess('/console/approvals')
                                        ? html`<sl-badge
                                            class="nav-section-badge solid"
                                            variant="primary"
                                            pill
                                            >${this._pendingApprovalsCount}</sl-badge
                                          >`
                                        : nothing
                                    }
                                  </summary>
                                  <ul class="nav-list">
                                    ${this._renderNavLink(
                                      '/console/approvals',
                                      html`<span class="nav-row"
                                        >Approvals${
                                          this._pendingApprovalsCount > 0
                                            ? html`<sl-badge
                                                class="solid"
                                                slot="suffix"
                                                variant="primary"
                                                pill
                                                >${this._pendingApprovalsCount}</sl-badge
                                              >`
                                            : nothing
                                        }</span
                                      >`
                                    )}
                                    ${
                                      this._canAccess(
                                        '/console/runtime-sessions'
                                      )
                                        ? html`<li>
                                            <a
                                              class="sidebar-link"
                                              href="/console/runtime-sessions"
                                              @click=${this._handleNavClick}
                                              ><span class="nav-row"
                                                >Session explorer</span
                                              ></a
                                            >
                                          </li>`
                                        : nothing
                                    }
                                    ${
                                      this._canShowWeeklyReview()
                                        ? this._renderNavLink(
                                            '/console/governance',
                                            html`<span
                                              class="nav-row"
                                              title="What last week's agent sessions did against your AI usage rules"
                                              >Weekly review</span
                                            >`
                                          )
                                        : nothing
                                    }
                                    ${this._renderNavLink(
                                      '/console/delivery-reports',
                                      html`<span
                                        class="nav-row"
                                        title="What landed each period and what the evidence supports against stated criteria"
                                        >Delivery reports</span
                                      >`
                                    )}
                                    ${
                                      this._canShowAuditEvents()
                                        ? this._renderNavLink(
                                            '/console/audit',
                                            html`<span class="nav-row"
                                              >All events</span
                                            >`
                                          )
                                        : nothing
                                    }
                                    ${this._renderNavLink(
                                      '/console/artifacts',
                                      html`<span class="nav-row"
                                        >Artifacts</span
                                      >`
                                    )}
                                    ${
                                      this._permissionsLoaded
                                        ? this._renderNavLink(
                                            '/console/settings/records',
                                            html`<span class="nav-row"
                                              >Records</span
                                            >`
                                          )
                                        : ''
                                    }
                                  </ul>
                                </details>
                              </li>
                            `
                          : nothing
                      }
                      <li class="nav-section-item">
                        <details
                          class="nav-section"
                          ?open=${this._isSettingsActive()}
                        >
                          <summary>
                            <sl-icon name="gear"></sl-icon>
                            <span class="sidebar-label">Settings</span>
                          </summary>
                          <ul class="nav-list">
                            ${this._renderNavGroup('Account', [
                              // Account holds the account name and the session
                              // artifact storage card, which every edition has
                              // and core pages link to. It used to hang off
                              // user_management, a flag only plugins set, so an
                              // open-source install had no way in from the nav.
                              this._renderNavLink(
                                '/console/settings/account',
                                html`<span class="nav-row">Account</span>`
                              ),
                              // Plans exist only where something is sold. Without
                              // the billing plugin the deployment has no catalog,
                              // no subscription and nothing for this page to say.
                              // It sits under Account because that is what it is
                              // about: what this account pays for.
                              this.features.billing
                                ? this._renderNavLink(
                                    '/console/settings/plan',
                                    html`<span class="nav-row">Plan</span>`
                                  )
                                : nothing,
                              // Subscription logins (Claude, ChatGPT/Codex) and
                              // how much of each usage window they have left.
                              this._renderNavLink(
                                '/console/settings/subscriptions',
                                html`<span class="nav-row">Subscriptions</span>`
                              ),
                              // Deliver Preloop to every seat of a Claude Team
                              // or Enterprise organization via managed settings.
                              this._renderNavLink(
                                '/console/settings/claude-organization',
                                html`<span class="nav-row"
                                  >Claude organization</span
                                >`
                              ),
                            ])}
                            ${this._renderNavGroup('People & access', [
                              hasCapability(this.features, 'fleet_coverage')
                                ? this._renderNavLink(
                                    '/console/settings/device-fleet',
                                    html`<span class="nav-row"
                                      >Device fleet</span
                                    >`
                                  )
                                : nothing,
                              this.features.user_management
                                ? this._renderNavLink(
                                    '/console/settings/users',
                                    html`<span class="nav-row">Users</span>`
                                  )
                                : nothing,
                              this.features.rbac === true
                                ? this._renderNavLink(
                                    '/console/settings/roles',
                                    html`<span class="nav-row">Roles</span>`
                                  )
                                : nothing,
                              this.features.team_management
                                ? this._renderNavLink(
                                    '/console/settings/teams',
                                    html`<span class="nav-row">Teams</span>`
                                  )
                                : nothing,
                              this.features.user_management ||
                              this.features.team_management
                                ? this._renderNavLink(
                                    '/console/settings/invitations',
                                    html`<span class="nav-row"
                                      >Invitations</span
                                    >`
                                  )
                                : nothing,
                              // Served by an extension plugin; the capability in
                              // /features is the only switch. Subaccounts have no
                              // entry: they are created from the Account page,
                              // and people and teams get access to them from the
                              // Users and Teams pages. This page is the overview
                              // of every grant.
                              this.canReadAccessGrants &&
                              hasCapability(this.features, 'account_hierarchy')
                                ? this._renderNavLink(
                                    '/console/settings/access-grants',
                                    html`<span class="nav-row"
                                      >Access grants</span
                                    >`
                                  )
                                : nothing,
                              this._renderNavLink(
                                '/console/settings/compliance',
                                html`<span class="nav-row">Compliance</span>`
                              ),
                            ])}
                            ${this._renderNavGroup('Developers', [
                              this._ciSetupAvailable &&
                              !this._profileUnavailable
                                ? this._renderNavLink(
                                    '/console/settings/ci-identities',
                                    html`<span class="nav-row"
                                      >CI identities</span
                                    >`
                                  )
                                : nothing,
                              this._renderNavLink(
                                '/console/settings/api-keys',
                                html`<span class="nav-row">API keys</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/runners',
                                html`<span class="nav-row">Runners</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/flows',
                                html`<span class="nav-row">Flows</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/webhooks',
                                html`<span class="nav-row">Webhooks</span>`
                              ),
                              hasCapability(this.features, 'chat_connections')
                                ? this._renderNavLink(
                                    '/console/settings/chat',
                                    html`<span class="nav-row"
                                      >Chat connections</span
                                    >`
                                  )
                                : nothing,
                              hasCapability(
                                this.features,
                                'anthropic_inference_hooks'
                              )
                                ? this._renderNavLink(
                                    '/console/settings/inference-hooks',
                                    html`<span class="nav-row"
                                      >Inference hooks</span
                                    >`
                                  )
                                : nothing,
                            ])}
                            ${this._renderNavGroup('Personal', [
                              this._renderNavLink(
                                '/console/settings/profile',
                                html`<span class="nav-row">Profile</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/my-access',
                                html`<span class="nav-row">My access</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/security',
                                html`<span class="nav-row">Security</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/appearance',
                                html`<span class="nav-row">Appearance</span>`
                              ),
                              this._renderNavLink(
                                '/console/settings/notification-preferences',
                                html`<span class="nav-row">Notifications</span>`
                              ),
                            ])}
                          </ul>
                        </details>
                      </li>
                      <!-- The kill switch sits outside Settings, at the foot of
                         the nav: an operator in an incident reaches it in one
                         click instead of expanding Settings and scanning past
                         a dozen configuration pages. -->
                      ${this._renderNavLink(
                        '/console/settings/emergency',
                        html`<span class="nav-row nav-emergency">
                          <sl-icon
                            name="exclamation-octagon"
                            slot="prefix"
                          ></sl-icon>
                          <span class="sidebar-label">Emergency</span>
                        </span>`
                      )}
                    </ul>
                  </nav>
                </div>`
        }

        <div
          class="main-view ${this._windowMode ? 'window-mode' : ''}"
          ?inert=${this._newFrame && this._drawerOpen}
        >
          ${
            this._windowMode
              ? nothing
              : html`<console-header
                    ?overview=${this._isNavActive('/console', true)}
                    ?new-frame=${this._newFrame}
                    .countScope=${this._newFrame && currentConsoleSession()?.enabled ? getConsolePreferences().scope : ''}
                    .inboxScope=${this._newFrame && this._canAccess('/console/approvals') ? getConsolePreferences().scope : ''}
                    .inboxRevision=${this._newFrame ? this._scope : ''}
                    .canViewRuns=${this._canAccess('/console/flows')}
                    .canDecide=${this._navAccess().can(['decide_approvals'])}
                    @inbox-count=${this._handleWaiting}
                    @inbox-count-failed=${this._countFailed}
                  >
                    ${
                      this._newFrame
                        ? this._renderNewTopBarSlots()
                        : html`<button
                            id="console-nav-toggle"
                            class="nav-toggle-button"
                            slot="nav-toggle"
                            type="button"
                            aria-controls="console-nav"
                            aria-expanded=${this._sidebarOpen ? 'true' : 'false'}
                            aria-label=${
                              this._sidebarOpen
                                ? 'Hide navigation'
                                : 'Show navigation'
                            }
                            @click=${this._handleSidebarToggle}
                          >
                            <sl-icon name="list" aria-hidden="true"></sl-icon>
                          </button>`
                    }
                    ${
                      this._newFrame &&
                      (!hasCapability(this.features, 'multi_account') ||
                        !!this._labelPending ||
                        !this._memberships)
                        ? html`<div
                            class="frame-account"
                            slot="account-switcher"
                            data-testid="frame-account"
                            title=${this._accountName}
                          >
                            <sl-icon
                              name="building"
                              aria-hidden="true"
                            ></sl-icon>
                            <span>${this._accountName}</span>
                          </div>`
                        : nothing
                    }
                    ${
                      this._newFrame &&
                      this._memberships &&
                      hasCapability(this.features, 'multi_account')
                        ? html`<account-switcher
                            slot="account-switcher"
                            .context=${this._accountContext()}
                          ></account-switcher>`
                        : hasCapability(this.features, 'multi_account') &&
                            !this._newFrame
                          ? html`<capability-extension
                              slot="account-switcher"
                              name="account-switcher"
                              .context=${this._accountContext()}
                            ></capability-extension>`
                          : nothing
                    }
                  </console-header>
                  <!-- The kill-switch banner sits directly under the header,
                       above the bypass banner: a halted account is the most
                       severe state and must be impossible to miss on any
                       console page (#157). -->
                  <kill-switch-banner
                    ?on-page=${/^\/console\/(settings\/)?emergency\/?$/.test(this._currentPath)}
                  ></kill-switch-banner>
                  ${this._newFrame ? html`<refused-decisions></refused-decisions>` : nothing}
                  <!-- A relaxed governance state is visible on every console
                       page, not just the approvals view. -->
                  <approval-bypass-banner></approval-bypass-banner>
                  <runner-policy-banner></runner-policy-banner>
                  <!-- Usage sits under both governance banners: it is
                       information, not a fault, and it renders nothing at
                       all on OSS, where the endpoint does not exist. -->
                  <usage-nudge-banner></usage-nudge-banner>
                  <console-reload-notice></console-reload-notice>`
          }
          <!-- The skip-link target. Not a <main>: lit-app's router outlet
               is already the document's <main>, and this shell renders
               inside it, so a second one would nest main in main. -->
          <div
            id="console-main"
            tabindex="-1"
            class="main-content ${
              this._fullBleed || this._windowMode ? 'full-bleed' : ''
            }"
            @request-full-bleed=${(e: CustomEvent) =>
              (this._fullBleed = !!e.detail)}
          >
            ${(() => {
              // The outlet renders only once the answer is known and it is
              // "yes". Rendering the slot while features and permissions are
              // still in flight let a routed view paint (and keep painting,
              // behind permission-denied) on a page the shell then refused.
              // A routed view is a light-DOM child, so dropping the slot only
              // hides it: views that carry data also check before fetching.
              if (!this._featuresLoaded || !this._permissionsLoaded) {
                return this.outletSkeletonHook();
              }
              const denied = this._deniedPermissionForPath(this._currentPath);
              return denied
                ? html`<permission-denied
                    focus-heading
                    required-permission=${denied}
                  ></permission-denied>`
                : html`<slot></slot>`;
            })()}
          </div>
          ${
            this._newFrame && !this._windowMode
              ? html`<console-bottom-bar
                  .findOnly=${this._agentDenied === true}
                  @focusin=${this._onBarFocus}
                  .owner=${navOwner(this._currentPath, this._currentSearch)}
                  .waiting=${this._newFrameBadge}
                  .partial=${this._newFramePartial}
                  @console-nav-open=${this._openDrawer}
                  @console-find-open=${this._openFind}
                ></console-bottom-bar>`
              : nothing
          }
          ${this._renderAgentPanel()}
        </div>
      </div>
    `;
  }

  private _agentOffered(): boolean {
    return this._agentEnabled() && !this._agentDenied;
  }

  private _agentEnabled(): boolean {
    return (
      this._newFrame &&
      !this._windowMode &&
      (this.features as Record<string, unknown> | undefined)?.preloop_agent ===
        true
    );
  }

  /**
   * Why Find cannot offer Ask, in the new frame only. Said plainly, so a
   * person is not left with a control that does nothing. Asks the agent
   * nothing: today's amount was read when Find opened.
   */
  private _agentUnavailableReason(): string {
    if (!this._newFrame || this._windowMode || !this._featuresLoaded) return '';
    if (this._agentDenied) return '';
    if (this._agentOffered()) return this._agentNotice;
    if (this._featuresUnavailable)
      return 'Could not check whether the Preloop agent is available.';
    return 'The Preloop agent is not turned on for this Preloop instance.';
  }

  private _renderAgentIndicator(): TemplateResult | typeof nothing {
    if (!this._agentEnabled() || this._agentDenied !== false) return nothing;
    const [icon, label] = {
      idle: ['chat-dots', 'Chat'],
      working: ['hourglass-split', 'Working'],
      unread: ['chat-fill', 'New reply'],
      decision: ['chat-square-text-fill', 'Decision needed'],
    }[this._agentStatus];
    const title = `Preloop agent · ${label}`;
    return html`<button
      type="button"
      slot="agent"
      class="agent-indicator"
      data-testid="agent-indicator"
      data-status=${this._agentStatus}
      title=${title}
      aria-label=${title}
      @click=${(event: MouseEvent) =>
        askPreloopAgent({
          scope: this._scope,
          trigger: event.currentTarget as HTMLElement,
        })}
    >
      <sl-icon name=${icon} aria-hidden="true"></sl-icon><span>${label}</span>
    </button>`;
  }

  private _renderAgentPanel(): TemplateResult | typeof nothing {
    if (!this._agentOffered()) return nothing;
    void import('../../components/preloop-agent-panel');
    return html`<preloop-agent-panel
      scope=${this._scope}
      @agent-status=${(event: CustomEvent<AgentStatus>) => {
        this._agentStatus = event.detail;
      }}
      account=${currentConsoleSession()?.cache.scope.account ?? ''}
    ></preloop-agent-panel>`;
  }

  /** Sidebar, rail and drawer of the new frame. */
  private _renderNewNavigation(): TemplateResult {
    const loading = !this._featuresLoaded || !this._permissionsLoaded;
    const access = this._navAccess();
    const path = this._currentPath;
    const denied =
      loading ||
      this._profileUnavailable ||
      router.location?.route.component === 'not-found-view' ||
      this._deniedPermissionForPath(path);
    return html`<console-navigation
      id="console-frame-nav"
      ?collapsed=${this._navHidden}
      .tree=${loading ? [] : navigationTree(access)}
      .foot=${loading ? [] : navigationFoot(access)}
      .path=${path}
      .search=${this._currentSearch}
      .owner=${denied ? null : navOwner(path, this._currentSearch)}
      .canStart=${access.can(['manage_account'])}
      .waiting=${this._newFrameBadge}
      .partial=${this._newFramePartial}
      ?open=${this._drawerOpen}
      ?loading=${loading}
      .warm=${this._warmLink}
      account=${this._accountName}
      @console-nav-open=${this._openDrawer}
      @console-nav-close=${this._closeDrawer}
    ></console-navigation>`;
  }

  /** The bar's first item, for the sidebar or the rail; not on a phone. */
  private _renderNavigationToggle(): TemplateResult {
    const hidden = this._navHidden;
    const waiting = hidden ? this._newFrameBadge : 0;
    const more = this._newFramePartial ? 'at least ' : '';
    return html`<button
      class="frame-nav-toggle"
      slot="nav-toggle"
      type="button"
      aria-controls="console-frame-nav"
      aria-expanded=${hidden ? 'false' : 'true'}
      aria-label=${
        (hidden ? 'Show navigation' : 'Hide navigation') +
        (waiting ? `, ${more}${waiting} waiting in Inbox` : '')
      }
      title=${hidden ? 'Show navigation' : 'Hide navigation'}
      @click=${this._toggleNavigation}
    >
      <sl-icon name="list" aria-hidden="true"></sl-icon>
      ${
        waiting
          ? html`<span class="count" aria-hidden="true"
              >${waiting > 99 ? '99+' : `${waiting}${this._newFramePartial ? '+' : ''}`}</span
            >`
          : nothing
      }
    </button>`;
  }

  /**
   * A failed read of the accounts is not "no other account". Keep the plain
   * name and ask again, slower each time, until the menu can show.
   */
  private _retryMemberships(attempt = 0): void {
    window.clearTimeout(this._membershipRetry);
    const profile = this._profile;
    const cache = currentConsoleSession()?.cache;
    if (
      this._memberships !== undefined ||
      !profile ||
      !this._newFrame ||
      !hasCapability(this.features, 'multi_account')
    )
      return;
    const current = () =>
      this.isConnected &&
      this._profile === profile &&
      currentConsoleSession()?.cache === cache;
    this._membershipRetry = window.setTimeout(
      () => {
        if (!current()) return;
        void readFrameAccount(profile.account_id, true).then((account) => {
          if (!current()) return;
          this._memberships = account.memberships;
          if (account.memberships) this._accountName = account.accountName;
          this.requestUpdate();
          this._retryMemberships(attempt + 1);
        });
      },
      Math.min(500 * 3 ** attempt, 60_000)
    );
  }

  /**
   * What the account switcher needs in the new frame: its menu style and
   * the collection pages a switch may keep. Empty in today's frame.
   */
  private _accountContext(): Record<string, unknown> {
    if (!this._newFrame) return {};
    const access = this._navAccess();
    const { tree, foot } = this._forms(this._catalogue);
    const pages = pageResults(
      tree,
      foot,
      access,
      getNavigation()?.preview_access
    );
    return {
      frame: 'new',
      accountId: this._profile?.account_id,
      memberships: this._memberships,
      collections: pages.map((page) => page.href).join('\n'),
    };
  }

  /**
   * The new top bar's own pieces, slotted into today's header: the button
   * for the navigation, Find (plain results) and Add (existing forms). The
   * phone Menu is in the bottom bar.
   */
  private _renderNewTopBarSlots(): TemplateResult {
    const access = this._navAccess();
    const { tree, foot, actions, findActions } = this._forms(this._catalogue);
    const navigation = this._scope ? getNavigation() : null;
    const sessions = this._findSessions;
    const mapAvailable = navigation?.children.home?.includes('map') ?? false;
    const planAvailable = navigation?.children.home?.includes('plan') ?? false;
    return html`${this._renderNavigationToggle()}<console-find-dialog
        slot="find"
        .findOnly=${this._agentDenied === true}
        .account=${currentConsoleSession()?.cache.scope.account ?? ''}
        @find-open=${(event: CustomEvent<string>) => {
          this._findTarget = { href: event.detail, scope: this._scope };
        }}
        .pages=${pageResults(tree, foot, access, navigation?.preview_access, mapAvailable, planAvailable)}
        .actions=${findActions}
        .supportEnabled=${!!navigation && access.feature('cloud_support')}
        .warm=${this._warmLink}
        .search=${this._findObjects(access)}
        .sessionSearch=${
          sessions && navigation
            ? (query: string, signal: AbortSignal) =>
                searchSessions(sessions, navigation.scope, query, signal)
            : null
        }
        .canStartSession=${canStartRunnerSession(this._permissions)}
        .launch=${this._launch}
        ?ask=${this._agentEnabled() && this._agentDenied === false && !this._agentNotice}
        askUnavailable=${this._agentUnavailableReason()}
        @refresh-actions=${this._refreshFindActions}
        scope=${this._scope}
      ></console-find-dialog>
      ${this._renderAgentIndicator()}
      <console-add-menu
        slot="add"
        .pending=${
          !!this._actionCache &&
          (!this._scope || this._loadingActions) &&
          addActionsFor(access, navigationTree(access), navigationFoot(access))
            .length > 0
        }
        .actions=${actions}
        .launch=${this._launch}
        @refresh-actions=${this._refreshActions}
      ></console-add-menu>`;
  }
}
