import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '../components/logo-component';
import { Router } from '../router';
import * as preferences from '../utils/console-preferences';
import {
  growNavigation,
  type Outcome,
  type Revealable,
  type Sidebar,
} from './navigation-growth';
import { warmDestination } from './navigation-more';
import './navigation-more';
import { consolePanel, legacyConsolePath } from '../console-route-aliases';
import { consolePanelMotion } from '../console-transition';

/**
 * The new console frame: sidebar (232 px), icon rail (64 px, 768 to
 * 1199 px), drawer (labels over the page) and the phone bottom bar, plus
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

/** Fixed order on every surface. */
const TREE: readonly EntrySpec[] = [
  { id: 'home', label: 'Home', icon: 'house', href: '/console' },
  { id: 'inbox', label: 'Inbox', icon: 'inbox', href: '/console/inbox' },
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
        label: 'CI connections',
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
        allowed: (a) =>
          a.capability('account_hierarchy') && a.can(['view_access_grants']),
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
    href: '/console/people/invitations',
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
        label: 'Chat connections',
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
  [/^\/console$/, 'home'],
  [/^\/console\/(attention|approvals|approval)(\/|$)/, 'inbox'],
  // A Talk page continues a conversation: Sessions owns it.
  [/^\/console\/agents\/[^/]+\/talk$/, 'sessions'],
  [/^\/console\/flow-conversations\//, 'sessions'],
  [/^\/console\/agents(\/|$)/, 'agents'],
  [
    /^\/console\/settings\/(ci-identities|compliance\/extensions)(\/|$)/,
    'agents',
  ],
  [
    /^\/console\/settings\/(users|teams|invitations|access-grants)(\/|$)/,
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
    if (panel === 'workflows') return 'rules';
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
  @media (max-width: 767px), (pointer: coarse) {
    :host {
      --frame-row: 44px;
      --frame-hit: 44px;
    }
  }
`;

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
  @property({ type: Boolean, reflect: true }) open = false;
  @property({ type: Boolean }) loading = false;
  /** The account name, shown first in the phone and rail drawer. */
  @property({ type: String }) account = '';
  /** Called on a link's focus or pointer intent (passive warming only). */
  @property({ attribute: false }) warm?: (href: string) => void;

  @property({ attribute: false }) path = '';
  /** Confirmed outcome choices for this membership. */
  @property({ attribute: false }) outcomes: readonly Outcome[] = [];
  @property({ type: Boolean }) canStart = false;

  @state() private _moreOpen = false;
  @state() private _loadFailed = false;
  @state() private _saveFailed = false;
  @state() private _group: NavEntryId | null = null;
  private _trigger?: HTMLElement;
  private _unsubscribe?: () => void;
  private _sidebar!: Sidebar;
  private _actions!: Sidebar;
  private _scope = '';
  // Keep automatic reveals through a refused write or a second visit while
  // the first save is in flight. The store owns optimistic pins and toggles.
  private _pending = new Set<Revealable>();
  private _saving = false;
  private _ready = false;
  private _all = false;

  @query('.vnav .close') private _closeButton?: HTMLButtonElement;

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
      }
      .logo {
        display: block;
        height: 24px;
        margin: 8px 20px 14px;
        flex: none;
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
      .foot {
        flex: none;
        max-height: 45%;
        overflow: auto;
        border-top: 1px solid var(--console-hairline);
        padding-top: 5px;
      }
      .more .count {
        background: none;
        color: var(--console-meta-color);
        font-variant-numeric: tabular-nums;
      }
      .group-row {
        display: flex;
        align-items: center;
      }
      .group-row a {
        min-width: 0;
      }
      .expand {
        flex: none;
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
      @media (pointer: fine) {
        .group-row:not(:hover):not(:focus-within)
          .expand[aria-expanded='false'] {
          opacity: 0;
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
        .static .nav-item .count {
          display: grid;
          position: absolute;
          top: 0;
          right: 5px;
          width: 18px;
          min-width: 18px;
          height: 18px;
          padding: 0;
        }
        .static .compact {
          display: flex;
          align-items: center;
          justify-content: center;
          flex: none;
          height: 34px;
          margin-bottom: 8px;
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
    this._unsubscribe = preferences.subscribeConsolePreferences(() =>
      this.requestUpdate()
    );
    void this._refresh();
  }

  disconnectedCallback(): void {
    this._unsubscribe?.();
    super.disconnectedCallback();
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
    const mask = preferences.getNavigation();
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
      this._group = null;
    }
    this._scope = saved.scope;
    this._ready = !!saved.scope && mask?.scope === saved.scope && !this.loading;
    this._all = saved.show_everything;
    const current = {
      owner: this.owner,
      path: this.path,
      outcomes: this.outcomes,
      pending: this._pending,
    };
    this._sidebar = growNavigation(this.tree, mask, saved, current);
    this._actions = growNavigation(this.foot, mask, saved, current);
  }

  protected updated(changed: Map<string, unknown>): void {
    if (changed.has('open') && this.open) {
      void this.updateComplete.then(() => this._closeButton?.focus());
    }
    if (changed.has('path') && changed.get('path') !== undefined)
      void this._refresh();
    if (!this._ready) return;
    if (changed.has('path') || changed.has('open')) {
      this.renderRoot
        .querySelector<HTMLElement>(
          this.open ? '.vnav [aria-current]' : '.static [aria-current]'
        )
        ?.scrollIntoView({ block: 'nearest' });
    }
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
    if (event.key !== 'Escape') return;
    event.stopPropagation();
    this._requestClose();
  };

  private _follow(event: MouseEvent, href: string): void {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button) {
      return;
    }
    event.preventDefault();
    if (this.open) this._requestClose();
    Router.go(href);
  }

  private _item(
    entry: NavEntry,
    extra: TemplateResult | typeof nothing
  ): TemplateResult {
    const current = (this._sidebar.owner ?? this._actions.owner) === entry.id;
    const item = html`<a
      class="nav-item"
      href=${entry.href}
      data-entry=${entry.id}
      title=${entry.label}
      aria-current=${current ? 'page' : nothing}
      @pointerenter=${() => {
        warmDestination(entry.href);
        this.warm?.(entry.href);
      }}
      @focus=${() => {
        warmDestination(entry.href);
        this.warm?.(entry.href);
      }}
      @click=${(e: MouseEvent) => this._follow(e, entry.href)}
      ><sl-icon name=${entry.icon} aria-hidden="true"></sl-icon
      ><span class="label">${entry.label}</span>${extra}</a
    >`;
    const links = entry.links.filter((link) => link.href !== entry.href);
    if (!links.length) return item;
    const expanded = this._group === entry.id;
    return html`<div class="group-row">
        ${item}
        <button
          class="expand"
          type="button"
          aria-expanded=${expanded}
          aria-label="More ${entry.label} pages"
          @click=${() => (this._group = expanded ? null : entry.id)}
        >
          <sl-icon
            name=${expanded ? 'chevron-up' : 'chevron-down'}
            aria-hidden="true"
          ></sl-icon>
        </button>
      </div>
      ${
        expanded
          ? html`<div class="more-panel">
              ${links.map(
                (link) =>
                  html`<a
                    href=${link.href}
                    @focus=${() => warmDestination(link.href)}
                    @pointerenter=${() => warmDestination(link.href)}
                    @click=${(e: MouseEvent) => this._follow(e, link.href)}
                    >${link.label}</a
                  >`
              )}
            </div>`
          : nothing
      }`;
  }

  private _tree(): TemplateResult[] {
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
                aria-label="${this.waiting} waiting"
                >${this.waiting}</span
              >`
            : nothing
        )
      );
    }
    return items;
  }

  private _more(): TemplateResult {
    const count = this._sidebar.dormant.length;
    return html`<button
      class="nav-item more"
      type="button"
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
      ?inert=${!popup && this.open}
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
              aria-label="Menu"
              title="Menu"
              aria-expanded="false"
              @click=${this._requestOpen}
            >
              <sl-icon name="list" aria-hidden="true"></sl-icon>
            </button>`
      }
      <a
        class="logo"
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
              ${this._tree()} ${this._more()}
              ${this._loadFailed || this._saveFailed ? this._retry() : nothing}`
        }
      </nav>
      <nav class="foot" aria-label="Account actions">
        ${this._actions.visible.map((entry) => this._item(entry, nothing))}
      </nav>
    </aside>`;
  }

  render(): TemplateResult {
    const agents = [...this._sidebar.visible, ...this._sidebar.dormant].some(
      (entry) => entry.id === 'agents'
    );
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
    ${
      this._moreOpen && this._ready
        ? html`<navigation-more
            .entries=${this._sidebar.dormant}
            .showAll=${this._all}
            .start=${this.canStart ? (agents ? '/console/agents?onboard=govern' : '/console') : null}
            @more-close=${async () => {
              this._moreOpen = false;
              await this.updateComplete;
              this._trigger?.focus();
            }}
          ></navigation-more>`
        : nothing
    }`;
  }
}

/** The phone bar: Home, Inbox, Find or ask, Menu. */
@customElement('console-bottom-bar')
export class ConsoleBottomBar extends LitElement {
  @property({ attribute: false }) owner: NavEntryId | null = null;
  @property({ type: Number }) waiting = 0;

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
      .navcount {
        padding-left: 4px;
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
        aria-current=${this.owner === id ? 'page' : nothing}
        @click=${(e: MouseEvent) => this._go(e, href)}
        ><sl-icon name=${icon} aria-hidden="true"></sl-icon
        ><span
          >${label}${
            id === 'inbox' && this.waiting > 0
              ? html`<span class="navcount">${this.waiting}</span>`
              : nothing
          }</span
        ></a
      >`;
    return html`<nav aria-label="Quick navigation" style="display:contents">
      ${link('home', '/console', 'house', 'Home')}
      ${link('inbox', '/console/inbox', 'inbox', 'Inbox')}
      <button
        type="button"
        @click=${(e: Event) => this._emit('console-find-open', e)}
      >
        <sl-icon name="search" aria-hidden="true"></sl-icon
        ><span>Find or ask</span>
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

/**
 * Find or ask, phase 1 placeholder: a page lookup over the permitted tree.
 * The full Find (actions, ask, microphone) replaces it in a later change.
 */
@customElement('console-find')
export class ConsoleFind extends LitElement {
  @property({ attribute: false }) pages: NavLink[] = [];
  @state() private _query = '';

  @query('input') private _input?: HTMLInputElement;

  static styles = [
    frameStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        width: min(36vw, 340px);
        position: relative;
      }
      .lead {
        position: absolute;
        left: 10px;
        top: 9px;
        font-size: 15px;
        color: var(--console-meta-color);
        pointer-events: none;
      }
      .kbd {
        position: absolute;
        right: 8px;
        top: 7px;
        padding: 1px 5px;
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        font-size: 11px;
        color: var(--console-meta-color);
        pointer-events: none;
      }
      input {
        box-sizing: border-box;
        width: 100%;
        height: 34px;
        padding: 0 52px 0 32px;
        border-radius: 4px;
        border: 1px solid var(--console-hairline);
        background: var(--console-page);
        color: inherit;
        font: inherit;
      }
      ul {
        position: absolute;
        left: 0;
        right: 0;
        top: 38px;
        z-index: 130;
        margin: 0;
        padding: 4px 0;
        list-style: none;
        background: var(--console-surface-raised, var(--console-surface));
        border: 1px solid var(--console-hairline);
        border-radius: 8px;
        max-height: 60vh;
        overflow: auto;
      }
      li a {
        display: block;
        padding: 6px 12px;
        text-decoration: none;
      }
      li a:hover,
      li a:focus-visible {
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px), (pointer: coarse) {
        input {
          height: 46px;
        }
        .lead {
          top: 15px;
        }
        .kbd {
          display: none;
        }
        li a {
          min-height: 44px;
          box-sizing: border-box;
          display: flex;
          align-items: center;
        }
      }
    `,
  ];

  /** Move focus into the field (Cmd/Ctrl+K, the phone bar's Find). */
  override focus(): void {
    this._input?.focus();
  }

  private _matches(): NavLink[] {
    const q = this._query.trim().toLowerCase();
    if (!q) return [];
    return this.pages
      .filter((page) => page.label.toLowerCase().includes(q))
      .slice(0, 8);
  }

  private _open(href: string): void {
    this._query = '';
    Router.go(href);
  }

  render() {
    const matches = this._matches();
    return html`<sl-icon
        class="lead"
        name="search"
        aria-hidden="true"
      ></sl-icon>
      <span class="kbd" aria-hidden="true"
        >${navigator.platform.includes('Mac') ? '⌘K' : 'Ctrl K'}</span
      >
      <input
        type="search"
        aria-label="Find or ask"
        placeholder="Find or ask"
        .value=${this._query}
        @input=${(e: Event) =>
          (this._query = (e.target as HTMLInputElement).value)}
        @keydown=${(e: KeyboardEvent) => {
          if (e.key === 'Escape') this._query = '';
          if (e.key === 'Enter' && matches[0]) this._open(matches[0].href);
        }}
      />
      ${
        matches.length
          ? html`<ul>
              ${matches.map(
                (page) =>
                  html`<li>
                    <a
                      href=${page.href}
                      @click=${(e: MouseEvent) => {
                        e.preventDefault();
                        this._open(page.href);
                      }}
                      >${page.label}</a
                    >
                  </li>`
              )}
            </ul>`
          : nothing
      }`;
  }
}

/** Add, phase 1 placeholder: links to today's creation forms. */
@customElement('console-add')
export class ConsoleAdd extends LitElement {
  @property({ attribute: false }) actions: NavLink[] = [];
  @state() private _open = false;

  static styles = [
    frameStyles,
    css`
      :host {
        position: relative;
        display: inline-block;
      }
      .add {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: var(--frame-hit);
        padding: 0 12px;
        border-radius: 4px;
        border: 1px solid var(--console-button-border, var(--console-hairline));
        background: var(--console-button-face, transparent);
      }
      ul {
        position: absolute;
        right: 0;
        top: calc(100% + 6px);
        z-index: 130;
        min-width: 200px;
        margin: 0;
        padding: 4px 0;
        list-style: none;
        background: var(--console-surface-raised, var(--console-surface));
        border: 1px solid var(--console-hairline);
        border-radius: 8px;
      }
      li a {
        display: flex;
        align-items: center;
        min-height: 32px;
        padding: 0 12px;
        text-decoration: none;
      }
      li a:hover {
        background: var(--console-hover-tint);
      }
      @media (max-width: 767px), (pointer: coarse) {
        li a {
          min-height: 44px;
        }
      }
    `,
  ];

  render() {
    if (this.actions.length === 0) return nothing;
    return html`<button
        class="add"
        type="button"
        aria-haspopup="true"
        aria-expanded=${this._open ? 'true' : 'false'}
        @click=${() => (this._open = !this._open)}
        @keydown=${(e: KeyboardEvent) => {
          if (e.key === 'Escape') this._open = false;
        }}
      >
        <sl-icon name="plus-lg" aria-hidden="true"></sl-icon> Add
      </button>
      ${
        this._open
          ? html`<ul>
              ${this.actions.map(
                (action) =>
                  html`<li>
                    <a
                      href=${action.href}
                      @click=${(e: MouseEvent) => {
                        e.preventDefault();
                        this._open = false;
                        Router.go(action.href);
                      }}
                      >${action.label}</a
                    >
                  </li>`
              )}
            </ul>`
          : nothing
      }`;
  }
}

/** Add menu entries for the permitted tree (existing forms only). */
export function addActions(tree: readonly NavEntry[]): NavLink[] {
  const ids = new Set(tree.map((entry) => entry.id));
  const actions: NavLink[] = [];
  if (ids.has('agents'))
    actions.push({ label: 'Agent', href: '/console/agents' });
  if (
    ids.has('flows') &&
    tree
      .find((e) => e.id === 'flows')
      ?.links.some((link) => link.href === '/console/flows')
  )
    actions.push({ label: 'Flow', href: '/console/flows/new' });
  if (ids.has('tools'))
    actions.push({ label: 'Tool server', href: '/console/tools' });
  if (ids.has('models'))
    actions.push({ label: 'Model', href: '/console/models' });
  return actions;
}

/** Every permitted destination by name, for Find. */
export function findPages(
  tree: readonly NavEntry[],
  foot: readonly NavEntry[]
): NavLink[] {
  const pages = new Map<string, NavLink>();
  for (const entry of [...tree, ...foot]) {
    pages.set(entry.href, { label: entry.label, href: entry.href });
    for (const link of entry.links) {
      if (!pages.has(link.href)) {
        pages.set(link.href, {
          label:
            link.label === entry.label
              ? link.label
              : `${entry.label} › ${link.label}`,
          href: link.href,
        });
      }
    }
  }
  return [...pages.values()];
}

declare global {
  interface HTMLElementTagNameMap {
    'console-navigation': ConsoleNavigation;
    'console-bottom-bar': ConsoleBottomBar;
    'console-find': ConsoleFind;
    'console-add': ConsoleAdd;
  }
}
