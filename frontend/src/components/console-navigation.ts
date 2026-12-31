import { PersonalNotices, noticeWords } from '../utils/personal-notices';
import { disclose, motionSettled } from '../console-motion';
import { pressConsoleLink } from '../console-transition';
import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '../components/logo-component';
import { Router, warmDestination } from '../router';
import * as preferences from '../utils/console-preferences';
import {
  growNavigation,
  type Outcome,
  type Revealable,
  type Sidebar,
} from './navigation-growth';
import { consolePanel, legacyConsolePath } from '../console-route-aliases';
import { consolePanelMotion } from '../console-transition';

/**
 * The new console frame: sidebar (232 px), icon rail (64 px, 768 to
 * 1199 px), either of which the person can hide, drawer (labels over the page) and the phone bottom bar, plus
 * the Find and Add placeholders of the top bar.
 *
 * The frame only links and highlights. Routing, guards and the routed page
 * stay with the console shell and the one router; switching frames never
 * touches the page underneath.
 */

/** What the frame may show, resolved by the shell from the profile. */
export interface NavAccess {
  /** Any of these permissions (fail closed until the profile is known). */
  can(permissions: readonly string[]): boolean;
  /** A `/features` flag. */
  feature(name: string): boolean;
  /** A reported capability. */
  capability(name: string): boolean;
  /** The device fleet read is allowed for this person. */
  fleetAllowed: boolean;
  /** Instance admin. */
  superuser: boolean;
  /** CI identities are set up on this deployment. */
  ciSetup: boolean;
}

export type NavEntryId =
  | 'home'
  | 'inbox'
  | 'agents'
  | 'people'
  | 'devices'
  | 'tools'
  | 'models'
  | 'rules'
  | 'flows'
  | 'runs'
  | 'sessions'
  | 'audit'
  | 'spend'
  | 'reports'
  | 'invite'
  | 'settings'
  | 'emergency';

/** A page inside an entry's group, for More and Find. */
export interface NavLink {
  label: string;
  href: string;
}

/** One resolved, permitted entry of the tree. */
export interface NavEntry {
  id: NavEntryId;
  label: string;
  icon: string;
  href: string;
  section?: string;
  links: NavLink[];
}

interface LinkSpec {
  label: string;
  href: string;
  allowed: (a: NavAccess) => boolean;
}

interface EntrySpec {
  id: NavEntryId;
  label: string;
  icon: string;
  section?: string;
  /** Entries without links open `href` whenever `allowed`. */
  href?: string;
  allowed?: (a: NavAccess) => boolean;
  /** First permitted link is the entry's target, unless `target` says. */
  links?: LinkSpec[];
  target?: (a: NavAccess) => string;
}

const always = (): boolean => true;
const perm =
  (...permissions: string[]) =>
  (a: NavAccess): boolean =>
    a.can(permissions);

/** Account assignments and hierarchy grants have separate managers. */
export function showPeopleAccess(access: NavAccess): boolean {
  return (
    (access.feature('user_management') && access.can(['manage_account'])) ||
    (access.capability('account_hierarchy') && access.can(['manage_users']))
  );
}

/** Fixed order on every surface. */
const TREE: readonly EntrySpec[] = [
  { id: 'home', label: 'Home', icon: 'house', href: '/console' },
  {
    id: 'inbox',
    label: 'Inbox',
    icon: 'inbox',
    href: '/console/inbox',
    links: [
      { label: 'Attention', href: '/console/inbox', allowed: always },
      {
        label: 'Approvals',
        href: '/console/inbox/approvals',
        allowed: perm('view_approvals'),
      },
    ],
  },
  {
    id: 'agents',
    label: 'Agents',
    icon: 'robot',
    section: 'Who',
    links: [
      {
        label: 'Agents',
        href: '/console/agents',
        allowed: perm('view_agents'),
      },
      {
        label: 'CI identities',
        href: '/console/agents/connections/ci',
        allowed: (a) => a.ciSetup && a.can(['view_agents']),
      },
    ],
  },
  {
    id: 'people',
    label: 'People',
    icon: 'people',
    section: 'Who',
    links: [
      {
        label: 'Members',
        href: '/console/people',
        allowed: (a) => a.feature('user_management') && a.can(['view_users']),
      },
      {
        label: 'Roles',
        href: '/console/people/roles',
        allowed: (a) => a.feature('rbac') && a.can(['view_users']),
      },
      {
        label: 'Teams',
        href: '/console/people/teams',
        allowed: (a) => a.feature('team_management') && a.can(['view_teams']),
      },
      {
        label: 'Invitations',
        href: '/console/people/invitations',
        allowed: (a) =>
          (a.feature('user_management') || a.feature('team_management')) &&
          a.can(['invite_users', 'view_users']),
      },
      {
        label: 'Access',
        href: '/console/people/access',
        allowed: showPeopleAccess,
      },
    ],
  },
  {
    id: 'devices',
    label: 'Devices',
    icon: 'laptop',
    section: 'Who',
    href: '/console/devices',
    allowed: (a) => a.capability('fleet_coverage') && a.fleetAllowed,
  },
  {
    id: 'tools',
    label: 'Tools',
    icon: 'wrench',
    section: 'May use',
    href: '/console/tools',
    allowed: perm('view_tools', 'view_policies'),
  },
  {
    id: 'models',
    label: 'Models',
    icon: 'cpu',
    section: 'May use',
    href: '/console/models',
    links: [
      {
        label: 'Models',
        href: '/console/models',
        allowed: perm('view_ai_models'),
      },
      {
        label: 'Providers',
        href: '/console/models/providers',
        allowed: perm('view_ai_models'),
      },
    ],
    allowed: perm('view_ai_models'),
  },
  {
    id: 'rules',
    label: 'Rules',
    icon: 'shield',
    section: 'May use',
    href: '/console/rules',
    allowed: (a) =>
      (a.feature('policies_console') || a.superuser) &&
      a.can(['view_policies']),
  },
  {
    id: 'flows',
    label: 'Flows',
    icon: 'diagram-2',
    section: 'Work',
    links: [
      { label: 'Flows', href: '/console/flows', allowed: perm('view_flows') },
      {
        label: 'Trackers',
        href: '/console/flows/trackers',
        allowed: perm('view_trackers'),
      },
      {
        label: 'Issues',
        href: '/console/flows/trackers/issues',
        allowed: perm('view_trackers'),
      },
      {
        label: 'Proposals',
        href: '/console/flows/proposals',
        allowed: perm('view_flows'),
      },
      {
        label: 'Runners',
        href: '/console/flows/runners',
        allowed: perm('view_flows'),
      },
      {
        label: 'Flow settings',
        href: '/console/flows/settings',
        allowed: perm('view_flows'),
      },
    ],
  },
  {
    id: 'runs',
    label: 'Runs',
    icon: 'play',
    section: 'Work',
    href: '/console/runs',
    allowed: perm('view_flows'),
  },
  {
    id: 'sessions',
    label: 'Sessions',
    icon: 'chat-square',
    section: 'Work',
    links: [
      {
        label: 'All sessions',
        href: '/console/sessions',
        allowed: perm('view_runtime_sessions'),
      },
      {
        label: 'Can continue',
        href: '/console/sessions?view=continue',
        allowed: perm('view_runtime_sessions'),
      },
      {
        label: 'Worker results',
        href: '/console/sessions/worker-results',
        allowed: perm('view_runtime_sessions'),
      },
    ],
  },
  {
    id: 'audit',
    label: 'Audit log',
    icon: 'file-text',
    section: 'Record',
    links: [
      {
        label: 'Events',
        href: '/console/audit',
        allowed: perm('view_audit_logs'),
      },
      {
        label: 'Records',
        href: '/console/audit/records',
        allowed: perm('view_audit_logs', 'view_policies'),
      },
      {
        label: 'Artifacts',
        href: '/console/audit/artifacts',
        allowed: perm('view_runtime_sessions'),
      },
    ],
  },
  {
    id: 'spend',
    label: 'Spend',
    icon: 'currency-dollar',
    section: 'Record',
    links: [
      { label: 'Spend', href: '/console/spend', allowed: perm('view_cost') },
      {
        label: 'Gateway traffic',
        href: '/console/spend/gateway',
        allowed: perm('view_cost'),
      },
    ],
  },
  {
    id: 'reports',
    label: 'Reports',
    icon: 'list-ul',
    section: 'Record',
    links: [
      {
        label: 'Delivery',
        href: '/console/reports/delivery',
        allowed: perm('view_flows'),
      },
      {
        label: 'Weekly review',
        href: '/console/reports/weekly-review',
        allowed: (a) =>
          a.capability('governance_review') &&
          a.can(['view_policies', 'view_cost']),
      },
      {
        label: 'Compliance',
        href: '/console/reports/compliance',
        allowed: perm('view_agents'),
      },
    ],
  },
];

const FOOT: readonly EntrySpec[] = [
  {
    id: 'invite',
    label: 'Invite people',
    icon: 'plus-lg',
    href: '/console/people/invitations?dialog=invite',
    allowed: (a) =>
      (a.feature('user_management') || a.feature('team_management')) &&
      a.can(['invite_users']),
  },
  {
    id: 'settings',
    label: 'Settings',
    icon: 'sliders2-vertical',
    // Account when allowed, otherwise the person's own settings.
    target: (a) =>
      a.can(['manage_account', 'view_billing'])
        ? '/console/settings/account'
        : '/console/settings/personal',
    links: [
      {
        label: 'Account',
        href: '/console/settings/account',
        allowed: perm('manage_account', 'view_billing'),
      },
      {
        label: 'Plan',
        href: '/console/settings/account/plan',
        allowed: (a) =>
          a.feature('billing') && a.can(['manage_account', 'view_billing']),
      },
      {
        label: 'Subscriptions',
        href: '/console/settings/account/subscriptions',
        allowed: perm('view_cost'),
      },
      {
        label: 'Claude organization',
        href: '/console/settings/account/claude-organization',
        allowed: perm('manage_account'),
      },
      {
        label: 'Sub-accounts',
        href: '/console/settings/account/subaccounts',
        allowed: (a) => a.capability('account_hierarchy'),
      },
      {
        // A section of the Account page, linked here so sign-on is found
        // where the second factor and keys are. The section checks again.
        label: 'Single sign-on',
        href: '/console/settings/account?tab=sso',
        allowed: (a) =>
          a.feature('enterprise_sso') && a.can(['manage_account']),
      },
      {
        label: 'API keys',
        href: '/console/settings/integrations/api-keys',
        allowed: always,
      },
      {
        label: 'Webhooks',
        href: '/console/settings/integrations/webhooks',
        allowed: perm('view_policies'),
      },
      {
        label: 'Chat',
        href: '/console/settings/integrations/chat',
        allowed: (a) => a.capability('chat_connections'),
      },
      {
        label: 'Inference hooks',
        href: '/console/settings/integrations/inference-hooks',
        allowed: (a) =>
          a.capability('anthropic_inference_hooks') &&
          a.can(['manage_policies']),
      },
      {
        label: 'Profile',
        href: '/console/settings/personal/profile',
        allowed: always,
      },
      {
        label: 'My access',
        href: '/console/settings/personal/access',
        allowed: always,
      },
      {
        label: 'Security',
        href: '/console/settings/personal/security',
        allowed: always,
      },
      {
        label: 'Appearance',
        href: '/console/settings/personal/appearance',
        allowed: always,
      },
      {
        label: 'Notifications',
        href: '/console/settings/personal/notifications',
        allowed: always,
      },
    ],
  },
  {
    id: 'emergency',
    label: 'Emergency stop',
    icon: 'stop-circle',
    href: '/console/emergency',
    allowed: perm('manage_kill_switch'),
  },
];

function resolve(specs: readonly EntrySpec[], access: NavAccess): NavEntry[] {
  const entries: NavEntry[] = [];
  for (const spec of specs) {
    const links = (spec.links ?? [])
      .filter((link) => link.allowed(access))
      .map(({ label, href }) => ({ label, href }));
    let href = spec.href;
    if (spec.links) {
      if (links.length === 0) continue;
      href = spec.target ? spec.target(access) : links[0]!.href;
    } else if (!(spec.allowed ?? always)(access)) {
      continue;
    }
    entries.push({
      id: spec.id,
      label: spec.label,
      icon: spec.icon,
      href: href!,
      section: spec.section,
      links,
    });
  }
  return entries;
}

/** All permitted destinations, including those still under More. */
export function navigationTree(access: NavAccess): NavEntry[] {
  return resolve(TREE, access);
}

/** The permitted foot: Invite people, Settings, Emergency stop. */
export function navigationFoot(access: NavAccess): NavEntry[] {
  return resolve(FOOT, access);
}

const OWNERS: ReadonlyArray<[RegExp, NavEntryId]> = [
  [/^\/console(\/(start|plan|map|delivery))?$/, 'home'],
  [/^\/console\/(attention|approvals|approval)(\/|$)/, 'inbox'],
  // A Talk page continues a conversation: Sessions owns it.
  [/^\/console\/agents\/[^/]+\/talk$/, 'sessions'],
  [/^\/console\/agent\/?$/, 'sessions'],
  [/^\/console\/flow-conversations\//, 'sessions'],
  [/^\/console\/agents(\/|$)/, 'agents'],
  [
    /^\/console\/settings\/(ci-identities|compliance\/extensions)(\/|$)/,
    'agents',
  ],
  [
    /^\/console\/settings\/(users|teams|invitations|access-grants|roles)(\/|$)/,
    'people',
  ],
  [/^\/console\/settings\/(device-fleet|compliance\/devices)(\/|$)/, 'devices'],
  [/^\/console\/tools(\/|$)/, 'tools'],
  [/^\/console\/ai-models(\/|$)/, 'models'],
  [/^\/console\/(policies|rule-editor)(\/|$)/, 'rules'],
  [/^\/console\/flows\/executions(\/|$)/, 'runs'],
  [/^\/console\/flow-executions(\/|$)/, 'runs'],
  [/^\/console\/(flows|trackers|issues|runners)(\/|$)/, 'flows'],
  [/^\/console\/settings\/(runners|flows)(\/|$)/, 'flows'],
  [/^\/console\/(sessions|runtime-sessions|worker-results)(\/|$)/, 'sessions'],
  [/^\/console\/(audit|artifacts)(\/|$)/, 'audit'],
  [/^\/console\/settings\/records(\/|$)/, 'audit'],
  [/^\/console\/(cost|api-usage)(\/|$)/, 'spend'],
  [/^\/console\/(delivery-reports|governance)(\/|$)/, 'reports'],
  [/^\/console\/settings\/compliance$/, 'reports'],
  [/^\/console\/settings\/emergency(\/|$)/, 'emergency'],
  [/^\/console\/settings(\/|$)/, 'settings'],
];

/**
 * The entry that owns a console path, through either path set. A path no
 * page claims (the in-shell not-found) has no owner, so nothing is falsely
 * marked current.
 */
export function navOwner(pathname: string, search = ''): NavEntryId | null {
  const path = legacyConsolePath(pathname);
  if (path === '/console/tools') {
    const panel = consolePanel(pathname, new URLSearchParams(search));
    if (panel === 'clients') return 'agents';
    if (panel === 'workflows') return 'inbox';
  }
  // New-only Settings children map to their old hosts already; the bare
  // Settings landing paths are Settings.
  for (const [pattern, id] of OWNERS) {
    if (pattern.test(path)) return id;
  }
  return null;
}

/** Shared look of every frame piece. Tokens only, no new colours. */
const frameStyles = css`
  :host {
    --frame-row: 33px;
    --frame-hit: 32px;
    font-size: 14px;
  }
  a,
  button {
    font: inherit;
    color: inherit;
  }
  button {
    background: none;
    border: 0;
    cursor: pointer;
    padding: 0;
  }
  a:focus-visible,
  button:focus-visible {
    outline: 2px solid var(--console-link-color);
    outline-offset: -2px;
  }
  sl-icon {
    font-size: 18px;
    flex: none;
  }
  .nav-item {
    display: flex;
    align-items: center;
    gap: 12px;
    height: var(--frame-row);
    padding: 0 17px;
    border-left: 3px solid transparent;
    color: var(--console-body-color, inherit);
    text-decoration: none;
    width: 100%;
    box-sizing: border-box;
    text-align: left;
  }
  .nav-item:hover {
    background: var(--console-hover-tint);
  }
  .nav-item[aria-current='page'] {
    background: var(--console-selected-tint);
    border-left-color: var(--console-link-color);
    color: var(--console-link-color);
    font-weight: 600;
  }
  .label {
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  a.pending {
    opacity: 0.7;
    background: var(--console-hover-tint);
  }
  .count {
    margin-left: auto;
    min-width: 20px;
    height: 20px;
    padding: 0 6px;
    box-sizing: border-box;
    border-radius: 10px;
    background: var(--console-action);
    color: var(--console-page);
    font-size: 12px;
    font-weight: 600;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
  /* Notices ask for nothing, so they are quiet text or a dot, never the
     solid count of decisions. */
  .notices {
    margin-left: auto;
    color: var(--console-meta-color);
    font-size: 12px;
    white-space: nowrap;
  }
  .notices + .count {
    margin-left: 0;
  }
  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --frame-row: 44px;
      --frame-hit: 44px;
    }
  }
`;

/** What a screen reader hears: decisions first, then notices, never summed. */
function inboxLabel(waiting: number, partial: boolean, unread: number): string {
  return [
    'Inbox',
    waiting > 0 && `${partial ? 'at least ' : ''}${waiting} waiting`,
    unread > 0 && noticeWords(unread),
  ]
    .filter(Boolean)
    .join(', ');
}

/**
 * Sidebar, rail and drawer. The shell owns the open state; the element
 * asks for changes with `console-nav-open` and `console-nav-close`.
 */
@customElement('console-navigation')
export class ConsoleNavigation extends LitElement {
  @property({ attribute: false }) tree: NavEntry[] = [];
  @property({ attribute: false }) foot: NavEntry[] = [];
  @property({ attribute: false }) owner: NavEntryId | null = null;
  @property({ type: Number }) waiting = 0;
  @property({ type: Boolean }) partial = false;
  private readonly notices = new PersonalNotices(this);
  @property({ type: Boolean, reflect: true }) open = false;
  @property({ type: Boolean }) loading = false;
  /** The person hid the sidebar and the rail. The drawer still opens. */
  @property({ type: Boolean, reflect: true }) collapsed = false;
  /** The account name, shown first in the phone and rail drawer. */
  @property({ type: String }) account = '';
  /** Called on a link's focus or pointer intent (passive warming only). */
  @property({ attribute: false }) warm?: (href: string | null) => void;

  @property({ attribute: false }) path = '';
  /** The query of the current address, to mark a sub-page such as a tab. */
  @property({ attribute: false }) search = '';
  /** Confirmed outcome choices for this membership. */
  @property({ attribute: false }) outcomes: readonly Outcome[] = [];
  @property({ type: Boolean }) canStart = false;

  @state() private _moreOpen = false;
  @state() private _loadFailed = false;
  @state() private _saveFailed = false;
  /**
   * Groups the person expanded. Each opens and closes on its own; the set
   * survives route changes and the drawer, and is cleared on a scope change.
   */
  @state() private _groups: ReadonlySet<NavEntryId> = new Set();
  /** Panel id of the group the person just opened, revealed after render. */
  private _reveal?: string;
  private _trigger?: HTMLElement;
  private _moreFailed = false;
  private _unsubscribe?: () => void;
  private _sidebar!: Sidebar;
  private _actions!: Sidebar;
  private _scope = '';
  // Keep automatic reveals through a refused write or a second visit while
  // the first save is in flight. The store owns optimistic pins and toggles.
  private _pending = new Set<Revealable>();
  private _saving = false;
  private _ready = false;
  /** The live mask is here. Until then the sidebar may be a kept copy. */
  private _live = false;
  private _all = false;

  @query('.vnav .close') private _closeButton?: HTMLButtonElement;
  @query('dialog.retry') private _moreStatus?: HTMLDialogElement;

  static styles = [
    frameStyles,
    consolePanelMotion,
    css`
      :host {
        display: contents;
      }
      .side {
        display: flex;
        flex-direction: column;
        background: var(--console-surface);
        border-right: 1px solid var(--console-hairline);
        padding: 14px 0 10px;
        box-sizing: border-box;
        height: 100%;
        min-height: 0;
        overflow: hidden;
      }
      .static {
        width: 232px;
        flex: none;
        overflow: clip;
        /* The shell sets the time for a click only; it is 0 otherwise. */
        transition: width var(--console-nav-motion, 0ms)
          var(--console-motion-easing, ease-out);
      }
      /* The rows keep their width and are cut off, so they do not squeeze. */
      .static > nav {
        min-width: 231px;
      }
      :host([collapsed]) .static {
        width: 0;
        border-right-width: 0;
      }
      /* The mark starts with the icons and headings and stands on the middle
         of the top bar. Its drawing begins 1 px inside its file and 1 px low. */
      .static .logo {
        margin: calc(13px - var(--frame-hit) / 2) 20px 17px 19px;
      }
      /* A full-size target (44 px in the drawer) around a 24 px mark. */
      .logo {
        display: flex;
        align-items: center;
        align-self: flex-start;
        min-height: var(--frame-hit);
        margin: 4px 20px 10px;
        flex: none;
      }
      .logo logo-component {
        height: 24px;
      }
      .compact {
        display: none;
      }
      .nav-item.account {
        cursor: default;
      }
      .nav-item.account .label {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      nav {
        display: flex;
        flex-direction: column;
        gap: 1px;
      }
      .navmain {
        flex: 1 1 auto;
        min-height: 112px;
        overflow: auto;
        scrollbar-width: thin;
      }
      .nav-label {
        flex: none;
        padding: 11px 20px 5px;
        font-size: var(--console-text-eyebrow, 11px);
        font-weight: 600;
        letter-spacing: 0.08em;
        text-transform: uppercase;
        color: var(--console-meta-color);
      }
      nav > * {
        flex: none;
      }
      /* Reserve the locally permitted rows until the scoped links arrive. */
      .foot-slot {
        height: var(--frame-row);
      }
      .foot {
        display: flex;
        flex-direction: column;
        flex: none;
        max-height: 45%;
        border-top: 1px solid var(--console-hairline);
        padding-top: 5px;
      }
      /* Emergency stop stands under the part that scrolls, so an open
         Settings group or a low window never moves it out of reach. */
      .foot-list {
        flex: 0 1 auto;
        min-height: 0;
        overflow: auto;
        scrollbar-width: thin;
      }
      .foot > .nav-item {
        flex: none;
      }
      .more .count {
        background: none;
        color: var(--console-meta-color);
        font-variant-numeric: tabular-nums;
      }
      /* The link spans the whole row, so the active tint and the count reach
         the right edge; the chevron sits over the link's end padding. */
      .group-row {
        position: relative;
      }
      .group-row > .nav-item {
        padding-right: var(--frame-hit);
      }
      .expand {
        position: absolute;
        top: 50%;
        right: 0;
        transform: translateY(-50%);
        width: var(--frame-hit);
        height: var(--frame-hit);
        display: grid;
        place-items: center;
        color: var(--console-meta-color);
      }
      .expand sl-icon {
        font-size: 14px;
      }
      .expand:hover {
        background: var(--console-hover-tint);
      }
      /* Dimmed at rest, never hidden: a mouse user must see that the group
         holds more pages (the Approvals list lives only there). */
      @media (pointer: fine) {
        .group-row:not(:hover):not(:focus-within)
          .expand[aria-expanded='false'] {
          opacity: 0.55;
        }
      }
      .more-panel {
        padding: 4px 0 8px;
        overflow: auto;
      }
      .retry {
        padding: 6px 20px;
      }
      .retry button {
        min-height: var(--frame-hit);
        color: var(--console-link-color);
      }
      dialog.retry {
        background: var(--console-surface-raised);
        color: var(--console-body-color);
        border: none;
        border-radius: 8px;
        box-shadow: var(--console-raised-shadow);
      }
      dialog.retry button {
        min-width: var(--frame-hit);
      }
      dialog.retry button + button {
        margin-left: 20px;
      }
      @media (max-width: 767px) {
        .vnav[data-more] {
          visibility: hidden;
        }
      }
      .more-panel a {
        display: flex;
        align-items: center;
        min-height: var(--frame-hit);
        padding: 0 20px 0 52px;
        color: var(--console-body-color, inherit);
        text-decoration: none;
        font-size: var(--console-text-meta, 13px);
      }
      .more-panel a:hover {
        background: var(--console-hover-tint);
      }
      .more-panel a[aria-current='page'] {
        background: var(--console-selected-tint);
        color: var(--console-link-color);
        font-weight: 600;
      }
      .skeleton {
        height: 14px;
        margin: 10px 20px;
        border-radius: 4px;
        background: var(--console-hover-tint);
      }
      .overlay {
        position: fixed;
        inset: 0;
        z-index: 120;
        background: color-mix(in srgb, var(--console-page) 65%, transparent);
      }
      .vnav {
        position: fixed;
        inset: 0 auto 0 0;
        width: 320px;
        max-width: 100%;
        z-index: 121;
        padding-top: max(14px, env(safe-area-inset-top));
        padding-bottom: env(safe-area-inset-bottom);
        padding-left: env(safe-area-inset-left);
      }
      .vnav .close {
        position: absolute;
        top: 7px;
        right: 9px;
        display: grid;
        place-items: center;
        min-width: var(--frame-hit);
        min-height: var(--frame-hit);
        border-radius: 4px;
      }
      .vnav .close:hover {
        background: var(--console-hover-tint);
      }
      @media (prefers-reduced-motion: no-preference) {
        .vnav {
          animation: drawer-in var(--console-panel-duration) ease-out;
        }
        @keyframes drawer-in {
          from {
            transform: translateX(-100%);
          }
        }
      }
      /* Rail: 64 px of icons, Menu opens the labels over the page. */
      @media (min-width: 768px) and (max-width: 1199px) {
        .static {
          width: 64px;
        }
        .static > nav,
        .static > .compact {
          min-width: 63px;
        }
        .static .logo,
        .static .nav-label,
        .static .label,
        .static .count,
        .static .expand,
        .static .more-panel {
          display: none;
        }
        .static .nav-item {
          justify-content: center;
          padding: 0 6px;
          position: relative;
        }
        .static .nav-item[data-entry='inbox'] {
          flex-direction: column;
          justify-content: flex-start;
          height: 44px;
          padding: 3px 6px 3px 3px;
          gap: 2px;
        }
        .static .nav-item .count {
          display: grid;
          margin: 0;
          width: max-content;
          min-width: 18px;
          height: 18px;
          padding: 0 4px;
        }
        .static .nav-item .count.badge {
          width: max-content;
          right: 2px;
          padding: 0 3px;
          font-variant-numeric: tabular-nums;
        }
        .static .nav-item .notices {
          position: absolute;
          top: 4px;
          right: 6px;
          width: 8px;
          height: 8px;
          border-radius: 50%;
          background: var(--console-link-color);
          font-size: 0;
        }
        .static .compact {
          display: flex;
          align-items: center;
          justify-content: center;
          flex: none;
          height: 34px;
          /* On the middle of the top bar. */
          margin: -3px 0 8px;
        }
      }
      @media (max-width: 767px) {
        .static {
          display: none;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    void this._prepareMore();
    this._unsubscribe = preferences.subscribeConsolePreferences(() =>
      this.requestUpdate()
    );
    void this._refresh();
  }

  disconnectedCallback(): void {
    this._unsubscribe?.();
    super.disconnectedCallback();
  }

  static async loadMore(): Promise<void> {
    await import('./navigation-more');
  }

  /** Only the new frame mounts this element. Do not block its first page. */
  private async _prepareMore(): Promise<void> {
    if (customElements.get('navigation-more')) return;
    try {
      await ConsoleNavigation.loadMore();
    } catch {
      this._moreFailed = true;
    }
    if (this._moreOpen) this.requestUpdate();
  }

  private async _refresh(): Promise<void> {
    this._loadFailed = false;
    const scope = preferences.getConsolePreferences().scope;
    try {
      await preferences.loadNavigation();
    } catch {
      if (
        this.isConnected &&
        scope === preferences.getConsolePreferences().scope
      )
        this._loadFailed = true;
    }
  }

  protected willUpdate(changed: Map<string, unknown>): void {
    const saved = preferences.getConsolePreferences();
    const live = preferences.getNavigation();
    const mask = live ?? preferences.getRememberedNavigation();
    if (this._scope !== saved.scope) {
      this._pending.clear();
      this._saveFailed = false;
      this._loadFailed = false;
      if (this.hasUpdated && saved.scope) void this._refresh();
    }
    if (
      this._scope !== saved.scope ||
      changed.has('path') ||
      changed.has('open')
    ) {
      this._moreOpen = false;
      if (this._scope !== saved.scope) this._groups = new Set();
    }
    this._scope = saved.scope;
    this._ready = !!saved.scope && mask?.scope === saved.scope && !this.loading;
    this._live = this._ready && !!live;
    this._all = saved.show_everything;
    const current = {
      owner: this.owner,
      path: this.path,
      outcomes: this.outcomes,
      pending: this._pending,
    };
    this._sidebar = growNavigation(this.tree, mask, saved, current);
    this._actions = growNavigation(this.foot, mask, saved, current);
    this._keepGroups();
  }

  /**
   * Drop groups the person can no longer see, so nothing open leaks across
   * permissions or scopes. A group never opens by itself: the sidebar keeps
   * its length while the person moves, and changes only when they change it.
   */
  private _keepGroups(): void {
    const visible = new Set(
      [...this._sidebar.visible, ...this._actions.visible]
        .filter((entry) => entry.links.some((l) => l.href !== entry.href))
        .map((entry) => entry.id)
    );
    const next = new Set([...this._groups].filter((id) => visible.has(id)));
    if (
      next.size !== this._groups.size ||
      [...next].some((id) => !this._groups.has(id))
    )
      this._groups = next;
  }

  /**
   * The sub-page link of an open group that matches this page: an exact
   * address with its query first, otherwise the same path without one.
   */
  private _currentLink(links: readonly NavLink[]): NavLink | undefined {
    const here = `${this.path}${this.search}`;
    return (
      links.find((link) => link.href === here) ??
      links.find((link) => !link.href.includes('?') && link.href === this.path)
    );
  }

  private _toggleGroup(id: NavEntryId, place: 'static' | 'vnav'): void {
    const next = new Set(this._groups);
    const opening = !next.delete(id);
    if (opening) next.add(id);
    this._groups = next;
    // Only the latest opening is revealed; closing it cancels the reveal.
    if (opening) this._reveal = `${place}-group-${id}`;
    else if (this._reveal === `${place}-group-${id}`) this._reveal = undefined;
  }

  /**
   * Scroll the nav list, never the page, so a group just opened is in view:
   * the whole group when it fits, otherwise its row and first pages.
   */
  private _revealGroup(panelId: string, settled = false): void {
    const panel = this.renderRoot.querySelector<HTMLElement>(`#${panelId}`);
    const row = panel?.previousElementSibling;
    const list = panel?.closest<HTMLElement>('.navmain, .foot-list');
    if (!panel || !row || !list) return;
    // Wait once. The motion can end before its mark is removed, and asking
    // again until the mark is gone would never let the page remove it.
    if (!settled && panel.dataset.disclose !== undefined) {
      void motionSettled(panel).then(() => {
        if (panel.isConnected) this._revealGroup(panelId, true);
      });
      return;
    }
    const box = list.getBoundingClientRect();
    const top = row.getBoundingClientRect().top - box.top;
    const bottom = panel.getBoundingClientRect().bottom - box.top;
    const view = list.clientHeight;
    let delta = 0;
    if (top < 0 || bottom - top > view) delta = top;
    else if (bottom > view) delta = bottom - view;
    if (delta) list.scrollTop += delta;
  }

  protected updated(changed: Map<string, unknown>): void {
    const reveal = this._reveal;
    this._reveal = undefined;
    if (reveal && changed.has('_groups')) this._revealGroup(reveal);
    if (changed.has('open') && this.open) {
      void this.updateComplete.then(() => this._closeButton?.focus());
    }
    if (changed.has('path') && changed.get('path') !== undefined)
      void this._refresh();
    if (!this._ready) return;
    if (this.isConnected && this._moreStatus && !this._moreStatus.open)
      this._moreStatus.showModal();
    if (changed.has('path') || changed.has('open')) {
      this.renderRoot
        .querySelector<HTMLElement>(
          this.open ? '.vnav [aria-current]' : '.static [aria-current]'
        )
        ?.scrollIntoView({ block: 'nearest' });
    }
    // A kept copy only draws. What to remember comes from the live answer.
    if (!this._live) return;
    for (const id of this._sidebar.additions) this._pending.add(id);
    if (!this._saving && !this._saveFailed && this._sidebar.additions.length)
      void this._remember();
  }

  private async _remember(): Promise<void> {
    const scope = this._scope;
    this._saving = true;
    this._saveFailed = false;
    const additions = this._sidebar.additions;
    try {
      await preferences.revealEntries(additions);
      if (scope === this._scope)
        for (const id of additions) this._pending.delete(id);
    } catch {
      if (scope === this._scope) this._saveFailed = true;
    } finally {
      this._saving = false;
      this.requestUpdate();
    }
  }

  private _requestOpen(event: Event): void {
    this.dispatchEvent(
      new CustomEvent('console-nav-open', {
        bubbles: true,
        composed: true,
        detail: { trigger: event.currentTarget },
      })
    );
  }

  private _requestClose = (): void => {
    this.dispatchEvent(
      new CustomEvent('console-nav-close', { bubbles: true, composed: true })
    );
  };

  private _onKeydown = (event: KeyboardEvent): void => {
    if (event.key === 'Tab') {
      this._wrapFocus(event);
      return;
    }
    if (event.key !== 'Escape') return;
    event.stopPropagation();
    this._requestClose();
  };

  /**
   * Keep Tab inside the open drawer: it is a modal dialog, and the page
   * behind it is inert, so leaving it would land on the document edge.
   *
   * @param event The Tab keydown inside the drawer.
   */
  private _wrapFocus(event: KeyboardEvent): void {
    const drawer = event.currentTarget as HTMLElement;
    const targets = [
      ...drawer.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled])'
      ),
    ].filter((el) => el.getClientRects().length > 0);
    if (!targets.length) return;
    const first = targets[0]!;
    const last = targets[targets.length - 1]!;
    const active = this.shadowRoot?.activeElement ?? null;
    if (event.shiftKey && active === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  }

  private _follow(event: MouseEvent, href: string): void {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button) {
      return;
    }
    event.preventDefault();
    if (this.open) this._requestClose();
    Router.go(href);
  }

  /** A link was reached. `null` says the pointer left it again. */
  private readonly _rest = (href: string): void => {
    warmDestination(href);
    this.warm?.(href);
  };
  private readonly _leave = (): void => this.warm?.(null);

  private _item(
    entry: NavEntry,
    extra: TemplateResult | typeof nothing,
    place: 'static' | 'vnav' = 'static'
  ): TemplateResult {
    const links = entry.links.filter((link) => link.href !== entry.href);
    const expanded = links.length > 0 && this._groups.has(entry.id);
    const owner = (this._sidebar.owner ?? this._actions.owner) === entry.id;
    // In an open group the sub-page carries the marker; closed, the entry.
    const sub = owner && expanded ? this._currentLink(links) : undefined;
    const current = owner && !sub;
    const item = html`<a
      class="nav-item"
      href=${entry.href}
      data-entry=${entry.id}
      aria-label=${
        entry.id === 'inbox'
          ? inboxLabel(this.waiting, this.partial, this.notices.unread)
          : entry.label
      }
      @pointerdown=${pressConsoleLink}
      title=${entry.label}
      aria-current=${current ? 'page' : nothing}
      @pointerenter=${() => this._rest(entry.href)}
      @pointerleave=${this._leave}
      @focus=${() => this._rest(entry.href)}
      @click=${(e: MouseEvent) => this._follow(e, entry.href)}
      ><sl-icon name=${entry.icon} aria-hidden="true"></sl-icon
      ><span class="label">${entry.label}</span>${
        entry.id === 'inbox' && this.notices.unread
          ? html`<span class="notices" aria-hidden="true"
              >${this.notices.unread} new</span
            >`
          : nothing
      }${extra}</a
    >`;
    if (!links.length) return item;
    const panel = `${place}-group-${entry.id}`;
    return html`<div class="group-row">
        ${item}
        <button
          class="expand"
          type="button"
          aria-expanded=${expanded}
          aria-controls=${panel}
          aria-label="More ${entry.label} pages"
          @click=${() => this._toggleGroup(entry.id, place)}
        >
          <sl-icon
            name=${expanded ? 'chevron-up' : 'chevron-down'}
            aria-hidden="true"
          ></sl-icon>
        </button>
      </div>
      ${disclose(
        expanded,
        () =>
          html`<div
            class="more-panel"
            id=${panel}
            role="group"
            aria-label="${entry.label} pages"
          >
            ${links.map(
              (link) =>
                html`<a
                  href=${link.href}
                  aria-current=${link === sub ? 'page' : nothing}
                  @pointerdown=${pressConsoleLink}
                  @focus=${() => this._rest(link.href)}
                  @pointerenter=${() => this._rest(link.href)}
                  @pointerleave=${this._leave}
                  @click=${(e: MouseEvent) => this._follow(e, link.href)}
                  >${link.label}</a
                >`
            )}
          </div>`
      )}`;
  }

  private _tree(place: 'static' | 'vnav'): TemplateResult[] {
    const items: TemplateResult[] = [];
    let section: string | undefined;
    for (const entry of this._sidebar.visible) {
      if (entry.section && entry.section !== section) {
        section = entry.section;
        // A heading prints only over a visible child: it is emitted here,
        // just before the first permitted entry of its section.
        items.push(
          html`<div class="nav-label" role="presentation">
            ${entry.section}
          </div>`
        );
      }
      items.push(
        this._item(
          entry,
          entry.id === 'inbox' && this.waiting > 0
            ? html`<span
                class="count badge"
                aria-label="${this.partial ? 'At least ' : ''}${this.waiting} waiting"
                >${this.waiting}${this.partial ? '+' : ''}</span
              >`
            : nothing,
          place
        )
      );
    }
    return items;
  }

  /** The current page's entry when the person moved it to More. */
  private _here(): Revealable | null {
    const owner = this._sidebar.owner;
    return (
      this._sidebar.dormant.find((entry) => entry.id === owner)?.id ?? null
    );
  }

  private _more(): TemplateResult {
    const count = this._sidebar.dormant.length;
    return html`<button
      class="nav-item more"
      type="button"
      aria-current=${this._here() ? 'page' : nothing}
      aria-haspopup="dialog"
      aria-expanded=${this._moreOpen}
      aria-label=${count ? 'More, ' + count + ' destinations' : 'More'}
      title="More"
      @click=${(event: MouseEvent) => {
        this._trigger = event.currentTarget as HTMLElement;
        this._moreOpen = true;
      }}
    >
      <sl-icon name="three-dots" aria-hidden="true"></sl-icon>
      <span class="label">More</span>
      ${count ? html`<span class="count">${count}</span>` : nothing}
    </button>`;
  }

  private async _closeMore(): Promise<void> {
    this._moreOpen = false;
    await this.updateComplete;
    this._trigger?.focus();
  }

  private _moreDialog(): TemplateResult {
    if (customElements.get('navigation-more')) {
      const saved = preferences.getConsolePreferences();
      return html`<navigation-more
        .entries=${this._sidebar.dormant}
        .shown=${this._sidebar.visible.filter((entry) =>
          (preferences.revealableEntries as readonly string[]).includes(
            entry.id
          )
        )}
        .here=${this._here()}
        .impersonating=${saved.impersonating}
        .showAll=${this._all}
        .start=${this.canStart ? '/console/start' : null}
        .anchor=${this._trigger ?? null}
        @more-close=${this._closeMore}
      ></navigation-more>`;
    }
    // A failed module URL can stay failed for this document. Offer a
    // voluntary reload, as for a failed route, and leave the page usable.
    return html`<dialog
      class="retry"
      aria-label="More"
      aria-describedby="more-status"
      @cancel=${this._closeMore}
      @keydown=${(event: KeyboardEvent) => {
        if (event.key === 'Escape') event.stopPropagation();
      }}
    >
      <p id="more-status" role=${this._moreFailed ? 'alert' : 'status'}>
        ${this._moreFailed ? 'More could not load.' : 'Loading More…'}
      </p>
      <button type="button" @click=${this._closeMore}>Close</button>
      ${
        this._moreFailed
          ? html`<button type="button" @click=${() => window.location.reload()}>
              Reload the page
            </button>`
          : nothing
      }
    </dialog>`;
  }

  private _retry(): TemplateResult {
    return html`<div class="retry" role="alert">
      ${this._loadFailed ? 'Navigation could not load.' : 'Could not save your sidebar.'}
      <button
        type="button"
        @click=${this._loadFailed ? this._refresh : this._remember}
      >
        Retry
      </button>
    </div>`;
  }

  private _side(popup: boolean): TemplateResult {
    return html`<aside
      class="side ${popup ? 'vnav' : 'static'}"
      data-console-panel=${popup ? '' : nothing}
      role=${popup ? 'dialog' : nothing}
      aria-modal=${popup ? 'true' : nothing}
      aria-label=${popup ? 'Menu' : nothing}
      ?data-more=${this._moreOpen}
      ?inert=${!popup && (this.open || this.collapsed)}
      @keydown=${popup ? this._onKeydown : nothing}
    >
      ${
        popup
          ? html`<button
              class="close"
              type="button"
              aria-label="Close"
              title="Close"
              @click=${this._requestClose}
            >
              <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
            </button>`
          : html`<button
              class="nav-item compact"
              type="button"
              aria-label="Show labels"
              title="Show labels"
              aria-haspopup="dialog"
              aria-expanded="false"
              @click=${this._requestOpen}
            >
              <sl-icon name="chevron-double-right" aria-hidden="true"></sl-icon>
            </button>`
      }
      <a
        class="logo"
        @pointerdown=${pressConsoleLink}
        href="/console"
        aria-label="Home"
        @click=${(e: MouseEvent) => this._follow(e, '/console')}
        ><logo-component></logo-component
      ></a>
      <nav
        class="navmain"
        aria-label=${popup ? 'Console navigation menu' : 'Console navigation'}
      >
        ${
          !this._ready
            ? this._loadFailed
              ? this._retry()
              : html`<div aria-busy="true">
                  <div class="skeleton"></div>
                  <div class="skeleton"></div>
                  <div class="skeleton"></div>
                </div>`
            : html`${
                popup && this.account
                  ? html`<div
                      class="nav-item account"
                      data-testid="drawer-account"
                    >
                      <sl-icon name="building" aria-hidden="true"></sl-icon
                      ><span class="label">${this.account}</span>
                    </div>`
                  : nothing
              }
              ${this._tree(popup ? 'vnav' : 'static')} ${this._more()}
              ${this._loadFailed || this._saveFailed ? this._retry() : nothing}`
        }
      </nav>
      <nav class="foot" aria-label="Account actions">
        ${
          this._ready
            ? html`<div class="foot-list">
                  ${this._actions.visible
                    .filter((entry) => entry.id !== 'emergency')
                    .map((entry) =>
                      this._item(entry, nothing, popup ? 'vnav' : 'static')
                    )}
                </div>
                ${this._actions.visible
                  .filter((entry) => entry.id === 'emergency')
                  .map((entry) =>
                    this._item(entry, nothing, popup ? 'vnav' : 'static')
                  )}`
            : this._loadFailed
              ? nothing
              : this.foot.map(
                  () => html`<div class="foot-slot" aria-hidden="true"></div>`
                )
        }
      </nav>
    </aside>`;
  }

  render(): TemplateResult {
    return html`${this._side(false)}
    ${
      this.open
        ? html`<div
              class="overlay"
              aria-hidden="true"
              @click=${this._requestClose}
            ></div>
            ${this._side(true)}`
        : nothing
    }
    ${this._moreOpen && this._ready ? this._moreDialog() : nothing}`;
  }
}

/** The phone bar: Home, Inbox, Find or ask, Menu. */
@customElement('console-bottom-bar')
export class ConsoleBottomBar extends LitElement {
  @property({ type: Boolean }) findOnly = false;
  @property({ attribute: false }) owner: NavEntryId | null = null;
  @property({ type: Number }) waiting = 0;
  @property({ type: Boolean }) partial = false;
  private readonly notices = new PersonalNotices(this);

  static styles = [
    frameStyles,
    css`
      :host {
        display: none;
      }
      @media (max-width: 767px) {
        :host {
          display: flex;
          flex: none;
          border-top: 1px solid var(--console-hairline);
          background: var(--console-surface);
          padding-bottom: env(safe-area-inset-bottom);
        }
      }
      a,
      button {
        display: flex;
        align-items: center;
        justify-content: center;
        flex-direction: column;
        gap: 4px;
        flex: 1 1 25%;
        height: 60px;
        min-width: 44px;
        font-size: var(--console-text-small, 13px);
        color: var(--console-meta-color);
        text-decoration: none;
      }
      [aria-current='page'] {
        color: var(--console-link-color);
      }
      a.pending {
        opacity: 0.7;
        background: var(--console-hover-tint);
      }
      /* Give the total the icon's slot so large counts stay readable and
         the Inbox label stays centered as the independent read settles. */
      a {
        position: relative;
      }
      .notices {
        position: absolute;
        top: 8px;
        right: calc(50% - 20px);
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: var(--console-link-color);
        font-size: 0;
      }
      .navcount {
        height: 18px;
        margin: 0;
        font-variant-numeric: tabular-nums;
      }
    `,
  ];

  private _go(event: MouseEvent, href: string): void {
    event.preventDefault();
    Router.go(href);
  }

  private _emit(name: string, event: Event): void {
    this.dispatchEvent(
      new CustomEvent(name, {
        bubbles: true,
        composed: true,
        detail: { trigger: event.currentTarget },
      })
    );
  }

  render() {
    const link = (id: NavEntryId, href: string, icon: string, label: string) =>
      html`<a
        href=${href}
        @pointerdown=${pressConsoleLink}
        aria-current=${this.owner === id ? 'page' : nothing}
        @click=${(e: MouseEvent) => this._go(e, href)}
        aria-label=${
          id === 'inbox' && (this.waiting > 0 || this.notices.unread)
            ? inboxLabel(this.waiting, this.partial, this.notices.unread)
            : nothing
        }
        >${
          id === 'inbox' && this.waiting > 0
            ? html`<span class="count navcount" aria-hidden="true"
                >${this.waiting}${this.partial ? '+' : ''}</span
              >`
            : html`<sl-icon name=${icon} aria-hidden="true"></sl-icon>`
        }<span>${label}</span>${
          id === 'inbox' && this.notices.unread
            ? html`<span class="notices" aria-hidden="true"></span>`
            : nothing
        }</a
      >`;
    return html`<nav aria-label="Quick navigation" style="display:contents">
      ${link('home', '/console', 'house', 'Home')}
      ${link('inbox', '/console/inbox', 'inbox', 'Inbox')}
      <button
        type="button"
        aria-haspopup="dialog"
        @click=${(e: Event) => this._emit('console-find-open', e)}
      >
        <sl-icon name="search" aria-hidden="true"></sl-icon
        ><span>${this.findOnly ? 'Find' : 'Find or ask'}</span>
      </button>
      <button
        type="button"
        aria-label="Menu"
        @click=${(e: Event) => this._emit('console-nav-open', e)}
      >
        <sl-icon name="list" aria-hidden="true"></sl-icon><span>Menu</span>
      </button>
    </nav>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'console-navigation': ConsoleNavigation;
    'console-bottom-bar': ConsoleBottomBar;
  }
}
