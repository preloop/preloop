import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { LOCATION_CHANGED, Router, warmDestination } from '../router';
import { agentKindLabel } from '../utils/agent-kinds';
import { legacyConsolePath } from '../console-route-aliases';
import {
  resolveAction,
  type ActionCatalogue,
} from '../services/action-catalogue';
import type { SessionReads } from '../session-reader-data';
import { consolePage } from './console-page';
import {
  openSessionWindow,
  sessionCaseHref,
  sessionEntryMode,
  type SessionMode,
} from '../utils/session-window';
import type { Membership } from '../hierarchy-api';
import type { SupportAssistant } from './support-assistant';
import type { NavAccess, NavEntry } from './console-navigation';
import { currentConsoleSession } from '../console-session';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import {
  canAskFromStart,
  readOnboardingAccess,
} from '../utils/onboarding-conversation';
import { FIND_EVENT, ONBOARDING_UNAVAILABLE } from './agent-ask';
import type { PreloopAgentPanel, SetupChoice } from './preloop-agent-panel';
import {
  DOCS_SITE,
  docsIndexLoaded,
  loadDocsIndex,
  searchDocs,
  type DocsMatch,
} from '../console-docs-search';

/**
 * The top bar's launchers in the new console frame: Find (plain results
 * over permitted pages, Add actions and scoped server matches) and Add
 * (the host pages' own forms). Neither runs a write.
 *
 * The server catalogue supplies the permitted actions. The console owns the
 * destinations, so a response can never provide an arbitrary navigation URL.
 */

// ---------------------------------------------------------------------------
// Plain-text matching

/** NFKC, case folded, trimmed, whitespace collapsed. A copy for matching. */
export function normalizeFindText(text: string): string {
  return text.normalize('NFKC').toLowerCase().trim().replace(/\s+/gu, ' ');
}

/** No match. Lower ranks are better. */
export const NO_MATCH = 4;

/**
 * Rank a label against a query: 0 exact label, 1 a leading phrase of the
 * action, 2 a word of the label starts with the query, 3 every query word
 * appears, otherwise {@link NO_MATCH}.
 */
export function rankFindLabel(
  query: string,
  label: string,
  phrases: readonly string[] = []
): number {
  const q = normalizeFindText(query);
  if (!q) return NO_MATCH;
  const n = normalizeFindText(label);
  if (q === n) return 0;
  if (
    phrases.some((phrase) => {
      const p = normalizeFindText(phrase);
      return q === p || q.startsWith(p + ' ');
    })
  ) {
    return 1;
  }
  const words = n.split(' ');
  if (words.some((_, i) => words.slice(i).join(' ').startsWith(q))) return 2;
  const parts = n.split(/[^\p{Letter}\p{Number}]+/u);
  return q
    .split(' ')
    .every((token) =>
      token.length <= 3 && /^[\p{Letter}\p{Number}]+$/u.test(token)
        ? parts.some((word) => word.startsWith(token))
        : n.includes(token)
    )
    ? 3
    : NO_MATCH;
}

/** One result row of Find. */
export type FindResult = {
  kind: 'page' | 'object' | 'action' | 'doc';
  /** Stable id for de-duplication and ties. */
  id: string;
  label: string;
  /** Type and scope, then one distinguishing detail. */
  detail: string;
  icon: string;
  href: string;
  group?: string;
  /** Canonical session id (runtime id or `thread-` alias) for Open in window. */
  runtimeSessionId?: string;
  sessionMode?: SessionMode;
  /** Leading phrases that select an action (`invite`). */
  phrases?: readonly string[];
  /** Other authorized names, e.g. a person's username. */
  aliases?: readonly string[];
  /** Configured Help links open without navigating the console. */
  open?: () => void;
  /** A short quote from a documentation page. */
  excerpt?: string;
};

/**
 * A documentation page as a Find row. It opens the public page in a new tab
 * and never navigates the console; the address comes from the local index.
 */
export function docsResult(match: DocsMatch): FindResult {
  const { page, heading } = match;
  return {
    kind: 'doc',
    id: page.url,
    label: page.title,
    detail: `Docs · ${heading ?? page.section}`,
    excerpt: page.excerpt,
    icon: 'book',
    href: page.url,
    open: () => window.open(page.url, '_blank', 'noopener,noreferrer'),
  };
}

export interface FindGroup {
  label: string;
  results: FindResult[];
}

function ranked(query: string, rows: readonly FindResult[]): FindResult[] {
  const seen = new Set<string>();
  return rows
    .map((row) => ({
      row,
      rank: Math.min(
        rankFindLabel(query, row.label, row.phrases),
        ...(row.aliases ?? []).map((name) =>
          Math.max(1, rankFindLabel(query, name))
        )
      ),
    }))
    .filter(({ rank }) => rank < NO_MATCH)
    .sort(
      (a, b) =>
        a.rank - b.rank ||
        a.row.label.localeCompare(b.row.label) ||
        a.row.id.localeCompare(b.row.id)
    )
    .map(({ row }) => row)
    .filter((row) => {
      const key = `${row.kind}:${row.id}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
}

/**
 * Exact titles and names lead, followed by other pages, objects and actions.
 * An empty query lists only the permitted pages.
 */
export function findGroups(
  query: string,
  pages: readonly FindResult[],
  actions: readonly FindResult[],
  objects: readonly FindResult[] = []
): FindGroup[] {
  const normalized = normalizeFindText(query);
  if (!normalized) return [{ label: 'Pages', results: [...pages] }];
  const groups = new Map<string, FindResult[]>();
  const exact: FindResult[] = [];
  for (const match of [...ranked(query, pages), ...ranked(query, objects)]) {
    if (normalizeFindText(match.label) === normalized) {
      exact.push(match);
      continue;
    }
    const label = match.kind === 'page' ? 'Pages' : (match.group ?? 'Agents');
    const rows = groups.get(label) ?? [];
    rows.push(match);
    groups.set(label, rows);
  }
  return [
    { label: 'Exact matches', results: exact },
    ...Array.from(groups, ([label, results]) => ({ label, results })),
    { label: 'Actions', results: ranked(query, actions) },
  ].filter((group) => group.results.length > 0);
}

// ---------------------------------------------------------------------------
// Pages and Add descriptors

const previousNames: Readonly<Record<string, readonly string[]>> = {
  '/console': ['overview', 'dashboard'],
  '/console?tab=briefing': ['home briefing', 'open briefing'],
  '/console/map': ['access map', 'coverage map', 'open map'],
  '/console/inbox': ['attention'],
  '/console/people': ['users', 'user management'],
  '/console/rules': ['policies'],
  '/console/rules/policy-file': ['yaml', 'preview policy file'],
  '/console/spend': ['cost', 'costs'],
  '/console/spend/gateway': ['api usage'],
  '/console/runs': ['executions', 'flow executions'],
  '/console/sessions': ['runtime sessions'],
  '/console/sessions?view=continue': ['resume conversations', 'conversations'],
  '/console/agents/connections': ['connected clients', 'agent connections'],
  '/console/people/access': ['access grants'],
  '/console/agents/connections/ci': ['ci identities', 'ci connections'],
  '/console/tools': ['mcp tools', 'mcp servers'],
  '/console/tools?setup=access': ['grant access'],
  '/console/models': ['ai models'],
  '/console/settings/account?tab=sso': ['sso', 'single sign on'],
  '/console/settings/personal/notifications': ['notification preferences'],
};

/** Find's page rows for the permitted tree and foot. */
export function pageResults(
  tree: readonly NavEntry[],
  foot: readonly NavEntry[],
  access: NavAccess,
  canPreview = false,
  mapAvailable = false
): FindResult[] {
  const rows = new Map<string, FindResult>();
  for (const entry of [...tree, ...foot]) {
    // The footer shortcut is a verb. Keep Invitations as the page result
    // and reserve "invite" for the authorized form, including on Enter.
    if (entry.id === 'invite') continue;
    const add = (label: string, href: string, detail: string) => {
      const existing = rows.get(href);
      if (existing) {
        if (existing.label !== label)
          existing.aliases = [...(existing.aliases ?? []), label];
        return;
      }
      rows.set(href, {
        kind: 'page',
        aliases: previousNames[href],
        id: href,
        label,
        detail,
        icon: entry.icon,
        href,
      });
    };
    add(
      entry.label,
      entry.href,
      entry.section ? `Page · ${entry.section}` : 'Page'
    );
    if (entry.id === 'home') {
      add(
        'Briefing',
        '/console?tab=briefing',
        'Page · Home · Overview and next steps'
      );
      if (access.can(['manage_account']))
        add('Start', '/console/start', 'Page · Home');
      if (mapAvailable)
        add('Map', '/console/map', 'Page · Home · Access and coverage');
    }
    for (const link of entry.links) {
      add(link.label, link.href, `Page · ${entry.label}`);
    }
    // Read the same tabs as the destination, including sections only
    // exposed on a nested page. Never synthesize a route from a query.
    const destinations = [entry.href];
    if (
      entry.id === 'flows' &&
      entry.links.some((link) => link.href === '/console/flows/trackers')
    )
      destinations.push('/console/flows/trackers');
    if (entry.id === 'tools' && !tree.some((item) => item.id === 'rules'))
      destinations.push('/console/rules/approval-workflows');
    if (entry.id === 'tools' && !tree.some((item) => item.id === 'agents'))
      add('Connections', '/console/agents/connections', 'Page · Agents');
    if (entry.id === 'tools' && canPreview && access.can(['view_tools']))
      add(
        'Give access',
        '/console/tools?setup=access',
        'Tools · Person or agent'
      );
    for (const href of destinations) {
      const [path, query] = href.split('?');
      const page = consolePage(path, query ?? '', access, tree, foot);
      for (const tab of [
        ...page.tabs,
        ...(page.sections ?? []),
        ...(page.more ?? []),
      ])
        add(tab.label, tab.href, `Page · ${entry.label}`);
    }
  }
  // The host only renders Test a call for account administrators.
  const connections = rows.get('/console/agents/connections');
  if (canPreview && connections && tree.some((entry) => entry.id === 'tools')) {
    connections.aliases = [
      ...(connections.aliases ?? []),
      'preview access',
      'test a call',
    ];
    connections.detail = 'Page · Agents · Test a call';
  }
  return [...rows.values()];
}

/** Read-only overlay. The shell checks its scope again on activation. */
export const WORK_ACTIVITY: FindResult = {
  kind: 'action',
  id: 'fleet-map.open',
  label: 'Work activity map',
  icon: 'diagram-3',
  href: '',
  aliases: ['fleet map', 'open fleet map', 'open work activity map'],
  detail: 'See how people, agents and providers connect to work.',
};

export const NEW_SESSION_ACTION: FindResult = {
  kind: 'action',
  id: 'session.start',
  label: 'New session',
  detail: 'Sessions · Choose a runner and workspace',
  icon: 'plus-circle',
  href: '/console/sessions?dialog=new-session',
  phrases: ['start a session', 'start session'],
};

const SUPPORT_ACTION: FindResult = {
  kind: 'action',
  id: 'support.open',
  label: 'Ask Preloop support',
  icon: 'question-circle',
  href: '',
  detail: 'Help · Open support',
  aliases: ['Help'],
};

/** One entry of the Add menu: a link to an existing creation form. */
export interface AddAction {
  id: string;
  label: string;
  /** The page that holds the form. */
  place: string;
  consequence: string;
  icon: string;
  href: string;
  phrases: readonly string[];
}

interface AddSpec extends AddAction {
  /** The tree entry (or foot entry) that must be permitted. */
  entry: string;
  /** The tree must hold this link under the entry, when given. */
  link?: string;
  allowed: (a: NavAccess) => boolean;
}

/** Tree order. Each opens the form the matching page already has. */
const ADD_SPECS: readonly AddSpec[] = [
  {
    id: 'agent.create',
    consequence: 'Choose a connection and tools.',
    label: 'Add an agent',
    place: 'Agents',
    icon: 'robot',
    href: '/console/agents',
    phrases: ['add an agent', 'add agent', 'new agent'],
    entry: 'agents',
    link: '/console/agents',
    allowed: (a) => a.can(['manage_own_agents', 'manage_agents']),
  },
  {
    id: 'agent.onboard',
    consequence: 'Bring existing agents under management.',
    label: 'Onboard agents',
    place: 'Agents',
    icon: 'laptop',
    href: '/console/agents?dialog=onboard',
    phrases: ['onboard agents', 'start discovery'],
    entry: 'agents',
    link: '/console/agents',
    allowed: (a) => a.can(['manage_agents']),
  },
  {
    id: 'agent.connect',
    consequence: 'Connect an app for tools without changing model routing.',
    label: 'Connect an agent',
    place: 'Connections',
    icon: 'plug',
    href: '/console/agents/connections?dialog=connect',
    phrases: [
      'connect an agent',
      'connect my app',
      'tools only',
      'tool discovery',
    ],
    entry: 'tools',
    allowed: () => true,
  },
  {
    id: 'person.invite',
    consequence: 'Choose a role and invite by email.',
    label: 'Invite a person',
    place: 'People',
    icon: 'people',
    href: '/console/people/invitations',
    phrases: ['invite', 'add a member'],
    entry: 'invite',
    allowed: (a) => a.can(['invite_users']),
  },
  {
    id: 'server.connect',
    consequence: 'Choose a server and sign-in.',
    label: 'Connect a server',
    place: 'Tools',
    icon: 'hdd-stack',
    href: '/console/tools',
    phrases: ['connect a server', 'add a server', 'add server'],
    entry: 'tools',
    allowed: (a) => a.can(['create_mcp_servers']),
  },
  {
    id: 'model.create',
    consequence: 'Choose a provider and model.',
    label: 'Add a model',
    place: 'Models',
    icon: 'cpu',
    href: '/console/models',
    phrases: ['add a model', 'add model', 'new model', 'connect a model'],
    entry: 'models',
    allowed: (a) => a.can(['create_ai_models']),
  },
  {
    id: 'rule.create',
    consequence: 'Allow, hold or refuse calls.',
    label: 'Write a rule',
    place: 'Rules',
    icon: 'shield',
    href: '/console/rules/edit',
    phrases: ['write a rule', 'new rule', 'add a rule'],
    entry: 'rules',
    allowed: (a) =>
      a.can(['manage_policies']) &&
      a.can(['manage_tools']) &&
      a.can(['view_approvals']),
  },
  {
    id: 'flow.create',
    consequence: 'Start with a preset or a blank flow.',
    label: 'New flow',
    place: 'Flows',
    icon: 'diagram-3',
    href: '/console/flows/new',
    phrases: [
      'new flow',
      'create a flow',
      'create flow',
      'add a flow',
      'build',
      'build a flow',
      'presets',
      'preset',
    ],
    entry: 'flows',
    link: '/console/flows',
    allowed: (a) => a.can(['create_flows']),
  },
  {
    id: 'tracker.connect',
    consequence: 'Choose repositories and hooks.',
    label: 'Connect a tracker',
    place: 'Flows',
    icon: 'git',
    href: '/console/flows/trackers',
    phrases: ['connect a tracker', 'add a tracker', 'add tracker'],
    entry: 'flows',
    link: '/console/flows/trackers',
    allowed: (a) => a.can(['create_trackers']),
  },
];

/**
 * The Add actions this person may open: the creation permission, and the
 * page that holds the form is in the permitted tree. Opening grants nothing;
 * the server checks the permission again on save.
 */
export function addActionsFor(
  access: NavAccess,
  tree: readonly NavEntry[],
  foot: readonly NavEntry[]
): AddAction[] {
  const entries = new Map([...tree, ...foot].map((e) => [e.id as string, e]));
  return ADD_SPECS.filter((spec) => {
    const entry = entries.get(spec.entry);
    if (!entry || !spec.allowed(access)) return false;
    if (
      spec.id === 'person.invite' &&
      !entries.get('people')?.links.some((link) => link.href === spec.href)
    )
      return false;
    return !spec.link || entry.links.some((link) => link.href === spec.link);
  }).map(({ id, label, place, consequence, icon, href, phrases }) => ({
    id,
    label,
    place,
    consequence,
    icon,
    href,
    phrases:
      id === 'agent.connect' && access.can(['manage_own_agents'])
        ? [...phrases, 'set up a managed agent', 'register an agent']
        : phrases,
  }));
}

/** Keep only installed, authorized forms, including the alias permission. */
export function catalogueActions(
  forms: AddAction[],
  catalogue?: ActionCatalogue,
  members = false
): AddAction[] {
  if (!catalogue) return [];
  const actions: AddAction[] = forms.flatMap((form) => {
    const action = resolveAction(catalogue, form.id);
    if (!action?.addable) return [];
    return [
      {
        ...form,
        href:
          action.id === 'person.invite'
            ? members
              ? '/console/people?dialog=invite'
              : // invite_users alone opens this address; the page lists no one.
                '/console/people/invitations?dialog=invite'
            : action.id === 'tracker.connect'
              ? '/console/flows/trackers?dialog=connect'
              : form.href,
        id: action.id,
        label: action.title,
        phrases: [...new Set([...form.phrases, ...action.phrases])],
      },
    ];
  });
  // Personal setup makes no credential grant and needs no directory access.
  const personal = resolveAction(catalogue, 'connection.signin');
  if (
    personal?.addable &&
    !actions.some((item) => item.id === 'agent.connect')
  ) {
    actions.push({
      id: personal.id,
      label: personal.title,
      phrases: [...personal.phrases, 'tool discovery'],
      place: 'Home',
      icon: 'plug',
      consequence: 'Check your own sign-in and available tools.',
      href: '/console?dialog=connect',
    });
  }
  return actions;
}

/** Role assignment is a Find action, outside the creation menu. */
export function roleActions(
  access: NavAccess,
  members: boolean,
  catalogue?: ActionCatalogue
): FindResult[] {
  if (
    !members ||
    !access.feature('rbac') ||
    !access.can(['assign_roles']) ||
    !catalogue
  )
    return [];
  const action = resolveAction(catalogue, 'role.assign');
  return action
    ? [
        {
          kind: 'action',
          id: action.id,
          label: action.title,
          phrases: action.phrases,
          detail: 'People · Choose a member',
          icon: 'people',
          href: '/console/people/roles?dialog=assign',
        },
      ]
    : [];
}

export function findOnlyActions(
  access: NavAccess,
  tree: readonly NavEntry[],
  catalogue?: ActionCatalogue
): AddAction[] {
  const pause = catalogue && resolveAction(catalogue, 'flow.pause');
  if (
    !pause ||
    !access.can(['edit_flows']) ||
    !tree.some((entry) =>
      entry.links.some((link) => link.href === '/console/flows')
    )
  )
    return [];
  return [
    {
      id: pause.id,
      label: pause.title,
      place: 'Flows',
      consequence: 'Stop new starts. Active runs will finish.',
      phrases: ['pause', ...pause.phrases],
      href: '/console/flows',
      icon: 'pause-circle',
    },
  ];
}

export type LaunchAction = (id: string, email?: string) => Promise<void>;

/** Only an unambiguous single address may travel from Find to the form. */
export function invitationDraft(id: string, text: string): string | undefined {
  if (id !== 'person.invite') return;
  const email = /^invite\s+([^\s,;<>]+)$/iu.exec(text.trim())?.[1];
  if (!email || email.length > 254 || !/^[^@]+@[^@]+\.[^@]+$/u.test(email))
    return;
  const field = document.createElement('input');
  field.type = 'email';
  field.value = email;
  return field.validity.valid && field.value === email ? email : undefined;
}

/** Add actions as Find rows. */
export function actionResults(actions: readonly AddAction[]): FindResult[] {
  return actions.map((action) => ({
    kind: 'action',
    id: action.id,
    label: action.label,
    detail: action.consequence,
    icon: action.icon,
    href: action.href,
    phrases: action.phrases,
  }));
}

// ---------------------------------------------------------------------------
// Scoped server matches

/** Reads names for Find. Must only return what the caller may open. */
export type ObjectSearch = (
  query: string,
  signal: AbortSignal
) => Promise<FindResult[]>;

const objectRoutes = {
  agent: ['Agent', 'robot', '/console/agents/'],
  flow: ['Flow', 'diagram-3', '/console/flows/'],
  server: ['Server', 'hdd-stack', '/console/tools?server='],
  model: ['Model', 'cpu', '/console/models/'],
  person: ['Person', 'person', '/console/people/'],
} as const;
export type SearchKind = keyof typeof objectRoutes;

interface NameMatch {
  kind: SearchKind;
  id: string;
  label: string;
  detail: string;
}

/** Never put typed text into request URLs, history, or destination links. */
export async function searchNames(
  scope: string,
  kinds: SearchKind[],
  query: string,
  signal: AbortSignal
): Promise<FindResult[]> {
  const response = await fetchWithAuth(REST_API_PREFIX + '/console/search', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ scope, kinds, query }),
    signal,
    passive: true,
    cache: 'no-store',
  });
  if (!response.ok) throw new Error('Could not search names.');
  const rows: NameMatch[] = await response.json();
  return rows
    .filter((row) => kinds.includes(row.kind))
    .map((row) => {
      const [type, icon, path] = objectRoutes[row.kind];
      const fact =
        row.kind === 'agent' ? agentKindLabel(row.detail) : row.detail;
      return {
        kind: 'object',
        id: row.kind + ':' + row.id,
        group: row.kind === 'person' ? 'People' : type + 's',
        label: row.label,
        aliases: row.kind === 'person' ? [row.detail] : [],
        detail: [type, 'This account', fact].filter(Boolean).join(' · '),
        icon,
        href: path + encodeURIComponent(row.id),
      };
    });
}

/** Keep transcripts out of Find and open only the exact returned target. */
export async function searchSessions(
  reads: SessionReads,
  scope: string,
  query: string,
  signal: AbortSignal
): Promise<FindResult[]> {
  const cancel = () => reads.clear();
  signal.addEventListener('abort', cancel, { once: true });
  try {
    const page = await reads.list({
      query,
      limit: 8,
      find_scope: scope,
      include_snippet_text: false,
    }).fresh;
    const matches = page.items.flatMap((row) => {
      // The canonical id: the runtime session, or the hosted thread alias.
      // Both open the case and both get Open in window.
      const canonical =
        row.runtime_session_id ||
        (row.conversation_id ? 'thread-' + row.conversation_id : '');
      if (!canonical) return [];
      const sessionMode = sessionEntryMode(row);
      const href = sessionCaseHref(canonical, { mode: sessionMode });
      const date = new Date(row.last_activity_at || row.started_at);
      const time = Number.isFinite(date.valueOf())
        ? date.toLocaleString(undefined, {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
          })
        : '';
      const state =
        row.state && row.state[0].toUpperCase() + row.state.slice(1);
      const source =
        row.agent_name ||
        (row.agent_kind && agentKindLabel(row.agent_kind)) ||
        (row.flow_id && 'Flow');
      const detail = ['Session', source || 'This account', time, state]
        .filter(Boolean)
        .join(' · ');
      return [
        {
          kind: 'object' as const,
          group: 'Sessions',
          id: 'session:' + row.id,
          runtimeSessionId: canonical,
          sessionMode,
          label: row.display_title,
          detail,
          aliases: [
            row.agent_name,
            row.title,
            row.terminal_location?.tab_label,
          ].filter((value): value is string => !!value),
          icon: 'chat-left-text',
          href,
        },
      ];
    });
    // Preserve a readable label even for sessions started in the same minute.
    return matches.map((row) =>
      matches.some(
        (other) =>
          other !== row &&
          other.label === row.label &&
          other.detail === row.detail
      )
        ? { ...row, detail: row.detail + ' · ' + row.id.slice(-6) }
        : row
    );
  } finally {
    signal.removeEventListener('abort', cancel);
  }
}

const CACHE_LIMIT = 50;
const objectCache = new Map<string, FindResult[]>();

/** Drop every cached server match (account change, sign-out). */
export function clearFindCache(): void {
  objectCache.clear();
}

if (typeof window !== 'undefined') {
  window.addEventListener('auth-change', clearFindCache);
}

function cacheGet(key: string): FindResult[] | undefined {
  return objectCache.get(key);
}

function cachePut(key: string, rows: FindResult[]): void {
  objectCache.delete(key);
  objectCache.set(key, rows);
  while (objectCache.size > CACHE_LIMIT) {
    objectCache.delete(objectCache.keys().next().value!);
  }
}

/** Delay before a server search, after the last keystroke. */
export const FIND_DEBOUNCE_MS = 150;

// ---------------------------------------------------------------------------
// Account and scope

/** `Root › Child › Grandchild` for a membership, over the memberships known. */
export function membershipPath(
  membership: Membership,
  memberships: readonly Membership[]
): string {
  const byId = new Map(memberships.map((m) => [m.account_id, m]));
  const names = [membership.account_name];
  const seen = new Set([membership.account_id]);
  let parent = membership.parent_account_id;
  while (parent && byId.has(parent) && !seen.has(parent)) {
    seen.add(parent);
    const next = byId.get(parent)!;
    names.unshift(next.account_name);
    parent = next.parent_account_id;
  }
  return names.join(' › ');
}

/** The line under a membership's name: Account, or whose sub-account. */
export function membershipKind(
  membership: Membership,
  memberships: readonly Membership[]
): string {
  const parent = memberships.find(
    (m) => m.account_id === membership.parent_account_id
  );
  if (parent) return `Sub-account of ${membershipPath(parent, memberships)}`;
  return membership.parent_account_id ? 'Sub-account' : 'Account';
}

/** View options that mean the same in every account. */
const PORTABLE_PARAMS = new Set(['tab', 'range', 'period', 'view']);

/**
 * Where the new frame lands after an account switch. A shared collection
 * page keeps its portable view options; an object link (an id from the
 * old account), a free-text query or a page that is not a known
 * collection goes Home. The fragment never carries over.
 */
export function portableSwitchUrl(
  url: string,
  collections: ReadonlySet<string>
): string {
  const parsed = new URL(url, 'http://local.invalid');
  const path = parsed.pathname.replace(/\/+$/, '') || '/console';
  const known =
    collections.has(path) || collections.has(legacyConsolePath(path));
  if (path === '/console' || !known) return '/console';
  const kept = new URLSearchParams();
  for (const [key, value] of parsed.searchParams) {
    if (PORTABLE_PARAMS.has(key)) kept.set(key, value);
  }
  const search = kept.toString();
  return search ? `${path}?${search}` : path;
}

// ---------------------------------------------------------------------------
// Shared styles (tokens only)

const launcherStyles = css`
  :host {
    font-size: 14px;
  }
  button {
    font: inherit;
    color: inherit;
    cursor: pointer;
  }
  sl-icon {
    flex: none;
    font-size: 16px;
  }
  .meta {
    display: block;
    font-size: var(--console-text-meta, 13px);
    color: var(--console-meta-color);
  }
  .eyebrow {
    margin: 12px 0 4px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--console-meta-color);
  }
  .item {
    display: flex;
    align-items: center;
    gap: 12px;
    box-sizing: border-box;
    width: 100%;
    min-height: 44px;
    padding: 6px 12px;
    border: 0;
    border-radius: 6px;
    background: transparent;
    text-align: left;
  }
  .item .grow {
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .item:hover,
  .item:focus-visible,
  .item.active {
    background: var(--console-hover-tint);
    outline: none;
  }
  .icon-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border: 0;
    border-radius: 4px;
    background: transparent;
  }
  .icon-button:hover,
  .icon-button:focus-visible {
    background: var(--console-hover-tint);
  }
  .button {
    min-height: 32px;
    padding: 0 14px;
    border-radius: 4px;
    border: 1px solid var(--console-button-border, var(--console-hairline));
    background: var(--console-button-face, transparent);
  }
  .button.primary {
    border-color: var(--sl-color-primary-600);
    background: var(--sl-color-primary-600);
    color: var(--sl-color-neutral-0);
  }
  .button[disabled] {
    opacity: 0.5;
    cursor: default;
  }
  @media (max-width: 767px), (pointer: coarse) {
    .icon-button,
    .button {
      min-width: 44px;
      min-height: 44px;
    }
  }
  @media (pointer: fine) and (min-width: 768px) {
    .item {
      min-height: 40px;
    }
  }
`;

// ---------------------------------------------------------------------------
// Find

let findDialogSeq = 0;

type FindChoice = FindResult | SetupChoice;

/**
 * Find: the top bar's field-shaped trigger and the dialog
 * it opens. Cmd/Ctrl+K and the phone bar's Find call {@link open}.
 */
@customElement('console-find-dialog')
export class ConsoleFindDialog extends LitElement {
  /** Permitted pages, from the same tree as the sidebar. */
  @property({ attribute: false }) pages: FindResult[] = [];
  /** Current form dispatcher, bound by the authenticated shell. */
  @property({ attribute: false }) launch?: LaunchAction;
  @property({ attribute: false }) actions: FindResult[] = [];
  @property({ attribute: false }) supportEnabled = false;

  /** The optional assistant can finish loading after the frame. */
  private get _canOpenSupport(): boolean {
    return (
      !!this.scope &&
      this.supportEnabled &&
      document.querySelector<SupportAssistant>('support-assistant')
        ?.available === true
    );
  }

  private get _availableActions(): FindResult[] {
    const rows = [...this.actions];
    if (this._canOpenSupport) rows.push(SUPPORT_ACTION);
    if (this.sessionSearch && this.canStartSession)
      rows.push(NEW_SESSION_ACTION);
    return rows;
  }

  /** Server name search for this person, or none. */
  @property({ attribute: false }) search: ObjectSearch | null = null;
  /** A separate, audited read. Only an explicit request may send words here. */
  @property({ attribute: false }) sessionSearch: ObjectSearch | null = null;
  @property({ attribute: false }) canStartSession = false;
  @property() account = '';
  /** Account and identity; a change drops matches of the previous one. */
  @property() scope = '';
  /** Only the panel in this frame may take the unsent words. */
  @property({ attribute: false }) agentPanel?: () => PreloopAgentPanel | null;
  /** Regular chat has its own access check and never implies setup help. */
  @property({ type: Boolean }) ask = false;
  /** Why Ask is not offered here, shown instead of the Ask row. */
  @property() askUnavailable = '';
  @state() private _docs: DocsMatch[] = [];
  @state() private _docsFailed = false;

  @state() private _open = false;
  @state() private _query = '';
  // A chosen row follows its identity when exact matches arrive above it.
  @state() private _chosen?: FindChoice | null;
  @state() private _setup?: SetupChoice;
  @state() private _askNote = '';
  @state() private _opening = false;
  @state() private _recheck = false;
  @state() private _full = false;
  private _admission?: AbortController;
  private _handoff?: AbortController;
  private _page = '';
  private _login: string | null = null;
  private _forgetScope?: () => void;
  // Never send a partial question to name search, even if Ask disappears.
  @state() private _local = false;
  @state() private _objects: FindResult[] = [];
  @state() private _searching = false;
  @state() private _searchFailed = false;
  @state() private _sessions: FindResult[] = [];
  @state() private _sessionStatus: 'idle' | 'pending' | 'done' | 'failed' =
    'idle';
  private _sessionController?: AbortController;

  @query('dialog') private _dialog?: HTMLDialogElement;
  @query('input.words') private _input?: HTMLInputElement;
  @query('button.trigger') private _trigger?: HTMLButtonElement;

  @property({ attribute: false }) warm?: (href: string) => void;
  private _returnFocus: HTMLElement | null = null;
  private _timer: ReturnType<typeof setTimeout> | undefined;
  private _controller: AbortController | null = null;
  private _generation = 0;
  private readonly _uid = `find-${++findDialogSeq}`;

  static styles = [
    launcherStyles,
    css`
      :host {
        display: block;
        min-width: 0;
        width: min(36vw, 340px);
      }
      .trigger {
        display: flex;
        align-items: center;
        gap: 8px;
        box-sizing: border-box;
        width: 100%;
        height: 34px;
        padding: 0 8px 0 10px;
        border-radius: 4px;
        border: 1px solid var(--console-hairline);
        background: var(--console-page);
        color: var(--console-meta-color);
        text-align: left;
      }
      .trigger .grow {
        flex: 1;
      }
      .body.with-chat {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .with-chat [role='listbox'] {
        display: flex;
        flex-direction: column;
        min-height: 0;
      }
      .with-chat .matches {
        overflow-y: auto;
        min-height: 0;
      }
      .with-chat .field,
      .with-chat .session-scope {
        flex: none;
      }
      .with-chat .session-scope,
      .session-scope:has(.search-objects) {
        flex-wrap: wrap;
        margin-top: 0;
        gap: 8px;
      }
      .session-scope:has(.search-objects) .button {
        padding: 0 10px;
      }
      .item.ask {
        flex: none;
        margin-top: 4px;
        border-top: 1px solid var(--console-hairline);
        border-radius: 0;
        color: inherit;
        font: inherit;
        cursor: pointer;
      }
      .item.ask:hover,
      .item.ask:focus-visible {
        background: var(--console-hover-tint);
      }
      .item.ask.unavailable {
        cursor: default;
      }
      .item.ask.unavailable:hover {
        background: none;
      }
      .meta.excerpt {
        display: -webkit-box;
        -webkit-line-clamp: 2;
        -webkit-box-orient: vertical;
        overflow: hidden;
      }
      .kbd {
        padding: 1px 5px;
        border: 1px solid var(--console-hairline);
        border-radius: 4px;
        font-size: 11px;
      }
      dialog {
        box-sizing: border-box;
        width: min(560px, calc(100vw - 32px));
        max-height: min(640px, calc(100vh - 64px));
        margin: 12vh auto auto;
        padding: 0;
        border: 1px solid var(--console-hairline);
        border-radius: 10px;
        background: var(--console-surface-raised, var(--console-surface));
        color: inherit;
        display: none;
        flex-direction: column;
      }
      dialog[open] {
        display: flex;
      }
      dialog::backdrop {
        background: rgb(0 0 0 / 45%);
      }
      header,
      footer {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 12px 16px;
      }
      header {
        border-bottom: 1px solid var(--console-hairline);
      }
      header h2 {
        flex: 1;
        margin: 0;
        font-size: 15px;
        font-weight: 600;
      }
      footer {
        flex-wrap: wrap;
        justify-content: flex-end;
        border-top: 1px solid var(--console-hairline);
      }
      .body {
        flex: 1;
        min-height: 0;
        overflow: auto;
        padding: 16px;
      }
      .field {
        display: flex;
        align-items: center;
        gap: 8px;
        padding: 0 10px;
        border: 1px solid var(--console-hairline);
        border-radius: 6px;
      }
      .field input {
        flex: 1;
        min-width: 0;
        height: 34px;
        border: 0;
        background: transparent;
        color: inherit;
        font: inherit;
        outline: none;
      }
      .field:focus-within {
        border-color: var(--sl-color-primary-600);
      }
      .session-scope {
        display: flex;
        align-items: center;
        gap: 12px;
        margin-top: 8px;
      }
      .search-sessions {
        flex: none;
      }
      [role='listbox'] {
        margin-top: 4px;
      }
      .item {
        cursor: pointer;
      }
      .item.reserved {
        cursor: default;
        color: var(--console-meta-color);
      }
      .retry {
        border: 0;
        background: transparent;
        color: var(--sl-color-primary-600);
        text-decoration: underline;
      }
      .regular {
        margin-right: auto;
      }
      @media (max-height: 500px) {
        .with-chat [role='listbox'] {
          flex: none;
        }
      }
      .sr-only {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
        white-space: nowrap;
      }
      @media (max-width: 767px) {
        :host {
          width: auto;
        }
        .session-window,
        .trigger {
          display: none;
        }
        dialog {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          margin: 0;
          border: 0;
          border-radius: 0;
        }
        .field input {
          height: 44px;
        }
        footer {
          padding-bottom: calc(12px + env(safe-area-inset-bottom, 0px));
        }
      }
      @media (prefers-reduced-motion: reduce) {
        dialog {
          transition: none;
        }
      }
    `,
  ];

  /** Is the dialog showing. */
  get isOpen(): boolean {
    return this._open;
  }

  /** Open the dialog with focus in the words field. */
  async open(trigger?: HTMLElement | null): Promise<void> {
    if (this._open) {
      this._input?.focus();
      return;
    }
    this.dispatchEvent(new Event('refresh-actions'));
    this._returnFocus =
      trigger ??
      (document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null);
    this._open = true;
    // Only an explicit visit to review drafts can leave a question here.
    if (this._query && !this._current) this._query = '';
    this._local = this.ask;
    this._loadDocs();
    if (this.ask) this._bindChat();
    await this.updateComplete;
    if (!this._open || !this.isConnected) return;
    const dialog = this._dialog;
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    this._input?.focus();
  }

  /** Close, keep the page, and return focus to what opened it. */
  close(): void {
    this._forgetScope?.();
    this._forgetScope = undefined;
    this._query = '';
    this._page = '';
    this._login = null;
    this._hide();
  }

  private _hide(): void {
    if (!this._open) return;
    this._clearSetup();
    this._cancelSearch();
    this._open = false;
    this._objects = [];
    this._docs = [];
    this._chosen = undefined;
    this._searchFailed = false;
    if (this._dialog?.open) this._dialog.close();
    const target = this._returnFocus ?? this._trigger;
    this._returnFocus = null;
    target?.focus();
  }

  /** Focusing the element opens Find (Cmd/Ctrl+K, the phone bar). */
  override focus(): void {
    void this.open();
  }

  override connectedCallback(): void {
    super.connectedCallback();
    // A focused console select consumes keydown before it bubbles.
    document.addEventListener('keydown', this._onShortcut, true);
    window.addEventListener(FIND_EVENT, this._onFindRequest);
    window.addEventListener(ONBOARDING_UNAVAILABLE, this._withdraw);
    window.addEventListener(LOCATION_CHANGED, this._leave);
  }

  /** Another page (Start) asks Find to look for its words. */
  private _onFindRequest = (event: Event): void => {
    const words = (event as CustomEvent<{ query?: string }>).detail?.query;
    event.preventDefault();
    void this.open().then(() => {
      if (words && this._open) this._onInput(words.slice(0, 200));
    });
  };

  override disconnectedCallback(): void {
    document.removeEventListener('keydown', this._onShortcut, true);
    window.removeEventListener(FIND_EVENT, this._onFindRequest);
    window.removeEventListener(ONBOARDING_UNAVAILABLE, this._withdraw);
    window.removeEventListener(LOCATION_CHANGED, this._leave);
    this.close();
    super.disconnectedCallback();
  }

  /** Cmd/Ctrl+K from anywhere on the page, not only inside the shell. */
  private _onShortcut = (event: KeyboardEvent): void => {
    if (
      (event.metaKey || event.ctrlKey) &&
      !event.altKey &&
      event.key.toLowerCase() === 'k'
    ) {
      event.preventDefault();
      const source = event.composedPath()[0];
      void this.open(source instanceof HTMLElement ? source : null);
    }
  };

  protected override willUpdate(changed: Map<string, unknown>): void {
    const scopeChanged =
      (changed.has('scope') && changed.get('scope') !== undefined) ||
      (changed.has('account') && changed.get('account') !== undefined);
    const lostSessions =
      changed.has('sessionSearch') &&
      !this.sessionSearch &&
      !!changed.get('sessionSearch');
    const offerChanged = changed.has('ask') && changed.get('ask') !== undefined;
    if (scopeChanged || lostSessions) {
      // Another account: nothing typed or found for the last one stays.
      clearFindCache();
      this._cancelSearch();
      this._objects = [];
      this._query = '';
      this._docs = [];
      this._chosen = this._open ? null : undefined;
      this._searchFailed = false;
    }
    if (scopeChanged || lostSessions || offerChanged) {
      this._clearSetup();
      if (this._open && this.ask) {
        this._local = true;
        if (offerChanged) this._cancelSearch();
        this._bindChat();
      }
    } else if (
      this._setup &&
      (!this._current || !canAskFromStart(this.scope))
    ) {
      this._setupChanged();
    }
  }

  private _cancelSearch(): void {
    this._sessionController?.abort();
    this._sessionController = undefined;
    this._sessions = [];
    this._sessionStatus = 'idle';
    clearTimeout(this._timer);
    this._timer = undefined;
    this._controller?.abort();
    this._controller = null;
    this._generation++;
    this._searching = false;
  }

  private get _searchWords(): string {
    const q = normalizeFindText(this._query);
    return q.length > 256 || q.includes('@') || /^invite(?: |$)/u.test(q)
      ? ''
      : q;
  }

  private get _canSearchSessions(): boolean {
    return this._sessionStatus === 'idle' || this._sessionStatus === 'failed';
  }

  private renderSearchControls(): unknown {
    const objects =
      this._local && this.search && !!normalizeFindText(this._query);
    if (!this.sessionSearch && !objects) return nothing;
    const note = {
      idle: 'Session searches are logged.',
      pending: 'Searching session titles…',
      failed: 'Session search failed. Try again.',
      done: this._sessions.length
        ? 'Session matches included.'
        : 'No matching sessions.',
    };
    return html`<div class="session-scope">
      ${
        objects
          ? html`<button
              class="button search-objects"
              type="button"
              ?disabled=${!this._searchWords || this._searching}
              @click=${this._searchObjects}
            >
              Search objects
            </button>`
          : nothing
      }
      ${
        this.sessionSearch
          ? html`<button
                class="button search-sessions"
                type="button"
                aria-describedby="${this._uid}-session-note"
                ?disabled=${!this._searchWords || !this._canSearchSessions}
                @click=${this._searchSessions}
              >
                Search sessions
              </button>
              <span class="meta" role="status" id="${this._uid}-session-note"
                >${note[this._sessionStatus]}</span
              >`
          : nothing
      }
    </div>`;
  }

  private async _searchSessions(): Promise<void> {
    const q = this._searchWords;
    if (!this.sessionSearch || !q || !this._canSearchSessions) return;
    this._cancelHandoff();
    this._input?.focus();
    const controller = new AbortController();
    this._sessionController = controller;
    this._sessionStatus = 'pending';
    try {
      const rows = await this.sessionSearch(q, controller.signal);
      if (controller.signal.aborted) return;
      this._sessions = rows;
      this._sessionStatus = 'done';
    } catch {
      if (!controller.signal.aborted) this._sessionStatus = 'failed';
    }
  }

  private _onInput(value: string): void {
    this._cancelHandoff();
    if (!this._recheck) this._askNote = '';
    this._full = false;
    this._query = value;
    this._chosen = undefined;
    this._searchFailed = false;
    this._cancelSearch();
    // Local only: the docs index is a static module, so typing sends nothing.
    this._docs = searchDocs(value);
    const q = this._searchWords;
    if (this._local || this.ask || !q || !this.search) {
      this._objects = [];
      return;
    }
    const key = `${this.scope}\u0000${q}`;
    const hit = cacheGet(key);
    this._objects = hit ?? [];
    this._searching = true;
    this._timer = setTimeout(
      () => void this._runSearch(q, key),
      FIND_DEBOUNCE_MS
    );
  }

  private async _runSearch(q: string, key: string): Promise<void> {
    const search = this.search;
    if (!search) return;
    const generation = ++this._generation;
    const controller = new AbortController();
    this._controller = controller;
    try {
      const rows = await search(q, controller.signal);
      if (generation !== this._generation) return;
      cachePut(key, rows);
      this._objects = rows;
      this._searchFailed = false;
    } catch {
      if (generation !== this._generation) return;
      this._objects = [];
      clearFindCache();
      this._searchFailed = true;
    } finally {
      if (generation === this._generation) {
        this._searching = false;
        this._controller = null;
      }
    }
  }

  private _searchObjects(): void {
    // Neither explicit discovery nor a retry repeats an audited session read.
    const q = this._searchWords;
    if (!this._open || this._searching || !q || !this.search) return;
    this._cancelHandoff();
    this._searching = true;
    this._searchFailed = false;
    void this._runSearch(q, `${this.scope}\u0000${q}`);
    this._input?.focus();
  }

  private _warm(result: FindResult): void {
    if (!result.href || result.kind === 'doc') return;
    warmDestination(result.href);
    this.warm?.(result.href);
  }

  private _choose(result: FindResult | undefined): void {
    if (!result || !this._open) return;
    if (result.kind === 'action' && !this._availableActions.includes(result))
      return;
    if (result.open) {
      this.close();
      result.open();
      return;
    }
    const draft = invitationDraft(result.id, this._query);
    this._returnFocus = null;
    this.close();
    if (result.id === SUPPORT_ACTION.id) {
      if (this._canOpenSupport)
        window.dispatchEvent(new Event('preloop-open-support'));
    } else if (result.kind === 'action') void this.launch?.(result.id, draft);
    else {
      this.dispatchEvent(new CustomEvent('find-open', { detail: result.href }));
      Router.go(result.href);
    }
  }

  private _leave = (): void => this.close();

  private _cancelHandoff(): void {
    this._handoff?.abort();
    this._handoff = undefined;
    this._opening = false;
  }

  private _clearSetup(): void {
    this._admission?.abort();
    this._admission = undefined;
    this._cancelHandoff();
    this._setup = undefined;
    this._askNote = '';
    this._recheck = false;
    this._full = false;
  }

  private _withdraw = (event: Event): void => {
    if (
      this._open &&
      this.ask &&
      (event as CustomEvent).detail === this.scope
    ) {
      this._setupChanged();
    }
  };

  private _setupChanged(): void {
    this._clearSetup();
    this._askNote = 'Setup help changed. Your words are still here.';
    this._recheck = true;
  }

  private _bindChat(): void {
    this._forgetScope?.();
    this._page = location.href;
    this._login = getConsoleReaderIdentity();
    this._forgetScope = currentConsoleSession()?.cache.onDispose(this._leave);
    void this._checkSetup();
  }

  private get _current(): boolean {
    return (
      this.isConnected &&
      this._open &&
      this.ask &&
      !!this.scope &&
      !!this._login &&
      this._login === getConsoleReaderIdentity() &&
      this._page === location.href
    );
  }

  /** No query is needed to check the optional setup capability. */
  private async _checkSetup(): Promise<void> {
    const scope = this.scope;
    if (!this._current || !canAskFromStart(scope)) return;
    const retry = this._recheck;
    this._admission?.abort();
    this._admission = new AbortController();
    const { signal } = this._admission;
    try {
      const access = await readOnboardingAccess(scope, signal);
      if (signal.aborted || !this._current || this.scope !== scope) return;
      if (!access) {
        if (retry) this._askNote = 'Setup help is unavailable.';
        return;
      }
      this._askNote = '';
      this._recheck = false;
      this._setup = {
        kind: 'setup',
        remaining: Number(access.remaining_usd),
        daily: Number(access.daily_usd),
        target: {
          flowId: access.flow_id,
          modelId: access.model_id,
          revision: access.onboarding_revision,
        },
      };
    } catch {
      if (!signal.aborted && this._current) {
        this._askNote = 'Could not check setup help.';
        this._recheck = true;
      }
    }
  }

  private async _ask(choice: SetupChoice | null): Promise<void> {
    if (!this._current || this._opening || (choice && choice !== this._setup))
      return;
    if (choice) this._chosen = choice;
    const panel = this.agentPanel?.();
    if (!panel?.reviewFindDraft) {
      this._askNote = 'Chat is not ready. Your words are still here.';
      return;
    }
    this._handoff = new AbortController();
    const { signal } = this._handoff;
    this._opening = true;
    this._full = false;
    this._askNote = '';
    const scope = this.scope;
    const current = () =>
      this._current &&
      this.scope === scope &&
      this.agentPanel?.() === panel &&
      (!choice || (choice === this._setup && choice === this._chosen));
    try {
      const result = await panel.reviewFindDraft({
        scope,
        account: this.account,
        text: this._query,
        setup: choice,
        current,
        accepted: () => this.close(),
        signal,
      });
      if (signal.aborted) return;
      if (result === 'changed') this._setupChanged();
      else if (result === 'full') {
        this._full = true;
        this._askNote = panel.notice;
      } else if (result === 'busy')
        this._askNote = 'Chat changed. Your words are still here.';
    } catch {
      if (!signal.aborted) {
        this._setup = undefined;
        this._recheck = true;
        this._askNote = 'Could not check chat access.';
      }
    } finally {
      if (!signal.aborted) this._opening = false;
    }
  }

  /** Keep a refused question in this Find only, under its existing scope. */
  private _reviewDrafts(): void {
    const panel = this.agentPanel?.();
    if (
      !this._current ||
      !panel?.isConnected ||
      panel.scope !== this.scope ||
      panel.account !== this.account ||
      this._opening
    )
      return;
    this._hide();
    void panel.show();
  }

  private _activate(choice: FindChoice | undefined): void {
    if (choice?.kind === 'setup') void this._ask(choice);
    else this._choose(choice);
  }

  /** Load the local docs index once, then match the words typed so far. */
  private _loadDocs(): void {
    void loadDocsIndex().then(
      () => {
        const retry = this.renderRoot.querySelector(
          '[data-testid=find-docs-error] button.retry'
        );
        const held = !!retry && this.shadowRoot?.activeElement === retry;
        this._docsFailed = false;
        this._docs = searchDocs(this._query);
        // Retry leaves with the error. Only focus still on it moves, to the
        // words, so the docs below are one arrow key away. Focus a person
        // moved during the load, or a closed Find, is left alone.
        if (held)
          void this.updateComplete.then(() => {
            if (this._open && !this.shadowRoot?.activeElement)
              this._input?.focus({ preventScroll: true });
          });
      },
      () => {
        this._docsFailed = true;
      }
    );
  }

  private _onKeydown(
    event: KeyboardEvent,
    flat: FindChoice[],
    index: number
  ): void {
    if (event.isComposing) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!flat.length) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      this._cancelHandoff();
      const start = index < 0 && step < 0 ? 0 : index;
      this._chosen = flat[(start + step + flat.length) % flat.length];
      if (this._chosen.kind !== 'setup') this._warm(this._chosen);
      void this.updateComplete.then(() =>
        this.renderRoot
          .querySelector('[aria-selected=true]')
          ?.scrollIntoView({ block: 'nearest' })
      );
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (!event.repeat) this._activate(flat[index]);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      this.close();
    }
  }

  private _renderTrigger(): TemplateResult {
    const mac = /Mac|iPhone|iPad/.test(navigator.platform);
    return html`<button
      class="trigger"
      type="button"
      aria-haspopup="dialog"
      aria-keyshortcuts=${mac ? 'Meta+K' : 'Control+K'}
      @click=${(e: Event) => void this.open(e.currentTarget as HTMLElement)}
    >
      <sl-icon name="search" aria-hidden="true"></sl-icon>
      <span class="grow">Find or ask</span>
      <span class="kbd" aria-hidden="true">${mac ? '⌘K' : 'Ctrl K'}</span>
    </button>`;
  }

  render() {
    const groups = this._open
      ? findGroups(this._query, this.pages, this._availableActions, [
          ...this._objects,
          ...this._sessions,
        ])
      : [];
    if (this._open && this._docs.length && normalizeFindText(this._query))
      groups.push({ label: 'Docs', results: this._docs.map(docsResult) });
    const flat: FindChoice[] = groups.flatMap((group) => group.results);
    const count = flat.length;
    const hasQuery = !!normalizeFindText(this._query);
    const setup = hasQuery && this.ask ? this._setup : undefined;
    if (setup) flat.push(setup);
    // Setup is always opt-in. A withdrawn selection must never open row zero.
    const chosen = this._chosen;
    const activeIndex = chosen
      ? flat.findIndex((row) =>
          row.kind === 'setup' || chosen.kind === 'setup'
            ? row === chosen
            : row.kind === chosen.kind && row.id === chosen.id
        )
      : count && chosen !== null
        ? 0
        : -1;
    const active = flat[activeIndex];
    const sessionId =
      active?.kind === 'setup' ? undefined : active?.runtimeSessionId;
    const panel =
      this.ask && !hasQuery && this._open ? this.agentPanel?.() : null;
    const drafts =
      this._full ||
      (panel?.scope === this.scope &&
        panel.account === this.account &&
        (!!panel.draft || !!panel.setAside?.length));
    let index = 0;
    const listId = `${this._uid}-list`;
    const optionId = (i: number) => `${this._uid}-opt-${i}`;
    const announcement =
      active?.kind === 'setup' ? 'Ask about setup' : active?.detail;
    const hasActions = this._availableActions.length > 0;
    const prompt =
      this.search || this.sessionSearch
        ? hasActions
          ? 'Find a page, object or action'
          : 'Find a page or object'
        : hasActions
          ? 'Find a page or action'
          : 'Find a page';
    return html`${this._renderTrigger()}
      <dialog
        aria-labelledby="${this._uid}-title"
        @cancel=${(e: Event) => {
          e.preventDefault();
          this.close();
        }}
        @click=${(e: MouseEvent) => {
          if (e.target === this._dialog) this.close();
        }}
      >
        ${
          this._open
            ? html`<header>
                  <h2 id="${this._uid}-title">
                    ${this.ask ? 'Find or ask' : 'Find'}
                  </h2>
                  <button
                    class="icon-button"
                    type="button"
                    aria-label="Close"
                    @click=${() => this.close()}
                  >
                    <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
                  </button>
                </header>
                <div class="body ${this.ask ? 'with-chat' : ''}">
                  <div class="field">
                    <sl-icon name="search" aria-hidden="true"></sl-icon>
                    <input
                      class="words"
                      type="text"
                      role="combobox"
                      autocomplete="off"
                      maxlength="200"
                      spellcheck="false"
                      aria-label=${prompt}
                      placeholder=${prompt}
                      aria-expanded=${flat.length > 0 ? 'true' : 'false'}
                      aria-controls=${listId}
                      aria-autocomplete="list"
                      aria-activedescendant=${
                        active ? optionId(activeIndex) : ''
                      }
                      .value=${this._query}
                      @input=${(e: Event) =>
                        this._onInput((e.target as HTMLInputElement).value)}
                      @keydown=${(e: KeyboardEvent) => this._onKeydown(e, flat, activeIndex)}
                    />
                  </div>
                  ${this.renderSearchControls()}
                  <div id=${listId} role="listbox" aria-label="Results">
                    <div class="matches">
                      ${groups.map(
                        (group) =>
                          html`<div
                            role="group"
                            aria-label="${group.label}, ${group.results.length}"
                          >
                            <div class="eyebrow" aria-hidden="true">
                              ${group.label} · ${group.results.length}
                            </div>
                            ${repeat(
                              group.results,
                              (result) => result.kind + ':' + result.id,
                              (result) => {
                                const i = index++;
                                const isActive = result === active;
                                return html`<div
                                  id=${optionId(i)}
                                  role="option"
                                  class="item ${isActive ? 'active' : ''}"
                                  aria-selected=${isActive ? 'true' : 'false'}
                                  data-kind=${result.kind}
                                  data-href=${result.href ?? nothing}
                                  @pointerenter=${() => this._warm(result)}
                                  @mousemove=${() => (this._chosen = result)}
                                  @click=${() => this._choose(result)}
                                >
                                  <sl-icon
                                    name=${result.icon}
                                    aria-hidden="true"
                                  ></sl-icon>
                                  <span class="grow"
                                    ><span class="label">${result.label}</span
                                    ><span class="meta">${result.detail}</span
                                    >${
                                      result.excerpt
                                        ? html`<span class="meta excerpt"
                                            >${result.excerpt}</span
                                          >`
                                        : nothing
                                    }</span
                                  >${
                                    result.kind === 'doc'
                                      ? html`<span class="sr-only"
                                          >Opens in a new tab</span
                                        >`
                                      : nothing
                                  }
                                  ${
                                    isActive
                                      ? html`<sl-icon
                                          name="chevron-right"
                                          aria-hidden="true"
                                        ></sl-icon>`
                                      : nothing
                                  }
                                </div>`;
                              }
                            )}
                          </div>`
                      )}
                    </div>
                    ${
                      setup
                        ? html`<div
                            class="item ask ${active === setup ? 'active' : ''}"
                            role="option"
                            aria-selected=${active === setup}
                            id=${optionId(count)}
                            data-testid="find-ask"
                            @click=${() => this._ask(setup)}
                          >
                            <sl-icon name="stars" aria-hidden="true"></sl-icon>
                            <span class="grow">
                              <strong class="label"
                                >Ask the Preloop agent about setup</strong
                              >
                              <span class="meta"
                                >Built-in model · Review your draft and
                                allowance before sending.</span
                              >
                            </span>
                          </div>`
                        : nothing
                    }
                  </div>
                  ${
                    hasQuery && this._searching
                      ? html`<div
                          class="item reserved"
                          data-testid="find-server-row"
                        >
                          <sl-icon name="search" aria-hidden="true"></sl-icon>
                          <span class="grow"
                            >${
                              count
                                ? html`Looking for more matches<span
                                      class="meta"
                                      >You can open a match now.</span
                                    >`
                                : 'Searching…'
                            }</span
                          >
                        </div>`
                      : nothing
                  }
                  ${
                    hasQuery && this._searchFailed
                      ? html`<p class="meta" data-testid="find-server-error">
                          More results could not load.
                          <button
                            class="retry"
                            type="button"
                            @click=${this._searchObjects}
                          >
                            Retry
                          </button>
                        </p>`
                      : nothing
                  }
                  ${
                    hasQuery &&
                    !count &&
                    !this._searching &&
                    this._sessionStatus === 'idle' &&
                    !this._searchFailed
                      ? html`<p class="meta" data-testid="find-no-match">
                          ${
                            docsIndexLoaded()
                              ? 'No matches in pages or docs.'
                              : 'No matches in pages.'
                          }${setup ? '' : ' Try a page name.'}
                        </p>`
                      : nothing
                  }
                  ${
                    this.ask && (this._opening || this._askNote || drafts)
                      ? html`<div class="meta" role="status">
                          ${this._opening ? 'Checking chat access…' : this._askNote}
                          ${
                            drafts && !this._opening
                              ? html`<button
                                    class="retry"
                                    type="button"
                                    data-testid="find-review-drafts"
                                    @click=${this._reviewDrafts}
                                  >
                                    Review drafts
                                  </button>
                                  ${this._full ? 'Reopen Find to return to this question.' : nothing}`
                              : nothing
                          }
                          ${
                            this._recheck &&
                            !this._opening &&
                            canAskFromStart(this.scope)
                              ? html`<button
                                  type="button"
                                  class="retry"
                                  @click=${() => {
                                    this._input?.focus();
                                    void this._checkSetup();
                                  }}
                                >
                                  Check again
                                </button>`
                              : nothing
                          }
                        </div>`
                      : nothing
                  }
                  ${
                    !this.ask && this.askUnavailable && hasQuery
                      ? html`<div
                          class="item ask unavailable"
                          data-testid="find-ask-unavailable"
                          role="note"
                        >
                          <sl-icon name="stars" aria-hidden="true"></sl-icon>
                          <span class="grow"
                            ><span class="label">Chat is unavailable</span
                            ><span class="meta"
                              >${this.askUnavailable}
                              ${
                                this._docs.length
                                  ? 'The docs above may answer it.'
                                  : html`<a
                                        href=${DOCS_SITE}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        >Browse the docs</a
                                      >.`
                              }</span
                            ></span
                          >
                        </div>`
                      : nothing
                  }
                  ${
                    this._docsFailed && hasQuery
                      ? html`<p class="meta" data-testid="find-docs-error">
                          Docs could not load.
                          <button
                            class="retry"
                            type="button"
                            @click=${() => this._loadDocs()}
                          >
                            Retry
                          </button>
                        </p>`
                      : nothing
                  }
                  <div class="sr-only" role="status" aria-live="polite">
                    ${hasQuery ? `${count} ${count === 1 ? 'result' : 'results'}${announcement ? ', ' + announcement : ''}${setup ? ', setup help available' : ''}` : ''}
                  </div>
                </div>
                <footer>
                  ${
                    this.ask
                      ? html`<button
                          class="button regular"
                          type="button"
                          data-testid="find-regular-chat"
                          title="Open a new draft in regular chat"
                          ?disabled=${this._opening}
                          @click=${() => this._ask(null)}
                        >
                          Regular chat
                        </button>`
                      : nothing
                  }
                  <button
                    class="button"
                    type="button"
                    @click=${() => this.close()}
                  >
                    Cancel
                  </button>
                  ${
                    sessionId && this.account && active.kind !== 'setup'
                      ? html`<a
                          class="button session-window"
                          href=${sessionCaseHref(sessionId, { mode: active.sessionMode })}
                          @click=${(event: MouseEvent) => {
                            const outcome = openSessionWindow(
                              event,
                              this.account,
                              sessionId,
                              { mode: active.sessionMode }
                            );
                            if (outcome === 'window' || outcome === 'tab')
                              this.close();
                            else if (
                              outcome === 'link' ||
                              outcome === 'narrow'
                            ) {
                              event.preventDefault();
                              this._choose(active);
                            }
                          }}
                          >Open in window</a
                        >`
                      : nothing
                  }
                  <button
                    class="button primary"
                    type="button"
                    ?disabled=${!active || this._opening}
                    @click=${() => this._activate(active)}
                  >
                    ${active?.kind === 'setup' ? 'Ask' : active?.kind === 'action' && !active.open ? 'Open dialog' : 'Open'}
                  </button>
                </footer>`
            : nothing
        }
      </dialog>`;
  }
}

// ---------------------------------------------------------------------------
// Add

/**
 * Add: a secondary trigger and a menu of today's creation forms. A
 * selection closes the menu and opens the page that holds the form.
 * Hidden when nothing is addable.
 */
@customElement('console-add-menu')
export class ConsoleAddMenu extends LitElement {
  @property({ attribute: false }) launch?: LaunchAction;
  @property({ attribute: false }) actions: AddAction[] = [];
  @property({ type: Boolean }) pending = false;
  @state() private _open = false;
  @state() private _filter = '';

  @query('button.add') private _trigger?: HTMLButtonElement;

  static styles = [
    launcherStyles,
    css`
      :host {
        position: relative;
        display: inline-block;
      }
      .add {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 32px;
        padding: 0 12px;
        border-radius: 4px;
        border: 1px solid var(--console-button-border, var(--console-hairline));
        background: var(--console-button-face, transparent);
      }
      .menu {
        position: absolute;
        right: 0;
        top: calc(100% + 6px);
        z-index: 130;
        box-sizing: border-box;
        width: 314px;
        max-height: calc(100vh - 80px);
        overflow: auto;
        padding: 8px;
        background: var(--console-surface-raised, var(--console-surface));
        border: 1px solid var(--console-hairline);
        border-radius: 8px;
      }
      .menu-head {
        display: flex;
        align-items: center;
        padding: 0 0 4px 8px;
      }
      .menu-head b {
        flex: 1;
      }
      .foot {
        display: none;
      }
      @media (max-width: 767px) {
        .add {
          min-height: 44px;
        }
        .menu {
          position: fixed;
          inset: 0;
          width: auto;
          max-height: 100dvh;
          display: flex;
          flex-direction: column;
          border-radius: 0;
        }
        .item {
          flex-shrink: 0;
        }
        .foot {
          display: block;
          margin-top: auto;
          min-height: 44px;
          padding-bottom: env(safe-area-inset-bottom);
        }
      }
    `,
  ];

  private _items(): HTMLElement[] {
    return [...this.renderRoot.querySelectorAll<HTMLElement>('.menu .item')];
  }

  private async _show(): Promise<void> {
    this.dispatchEvent(new Event('refresh-actions'));
    this._open = true;
    await this.updateComplete;
    if (!this.isConnected || !this._open) return;
    this._items()[0]?.focus();
    document.addEventListener('pointerdown', this._outside, true);
  }

  protected override updated(): void {
    if (!this.actions.length) {
      this.close(false);
      return;
    }
    const url = new URL(location.href);
    if (
      url.searchParams.get('menu') !== 'add' ||
      url.searchParams.has('dialog')
    )
      return;
    url.searchParams.delete('menu');
    history.replaceState(history.state, '', url);
    if (!this._open) void this._show();
  }

  /** Close the menu; focus returns to Add unless a page was opened. */
  close(restoreFocus = true): void {
    if (!this._open) return;
    this._open = false;
    this._filter = '';
    document.removeEventListener('pointerdown', this._outside, true);
    if (restoreFocus) this._trigger?.focus();
  }

  private _outside = (event: Event) => {
    if (!event.composedPath().includes(this)) this.close(false);
  };

  override disconnectedCallback(): void {
    this.close(false);
    super.disconnectedCallback();
  }

  private _onMenuKeydown(event: KeyboardEvent): void {
    const items = this._items();
    const at = items.indexOf(
      (this.renderRoot as ShadowRoot).activeElement as HTMLElement
    );
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      this.close();
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      items[(at + step + items.length) % items.length]?.focus();
    } else if (event.key === 'Home' || event.key === 'End') {
      event.preventDefault();
      items[event.key === 'Home' ? 0 : items.length - 1]?.focus();
    } else if (
      !event.metaKey &&
      !event.altKey &&
      !event.ctrlKey &&
      (event.key === 'Backspace' ||
        (event.key.length === 1 && /\S/.test(event.key)))
    ) {
      event.preventDefault();
      this._filter =
        event.key === 'Backspace'
          ? this._filter.slice(0, -1)
          : this._filter + event.key.toLocaleLowerCase();
      void this.updateComplete.then(() => {
        (
          this._items()[0] ??
          this.renderRoot.querySelector<HTMLElement>('.icon-button')
        )?.focus();
      });
    }
  }

  private _choose(action: AddAction): void {
    this.close(false);
    void this.launch?.(action.id);
  }

  render() {
    if (!this.pending && this.actions.length === 0) return nothing;
    const matches = this.actions.filter((a) =>
      a.label.toLocaleLowerCase().includes(this._filter)
    );
    return html`<button
        class="add"
        type="button"
        ?disabled=${this.pending}
        aria-busy=${this.pending ? 'true' : 'false'}
        aria-haspopup="menu"
        aria-expanded=${this._open ? 'true' : 'false'}
        @click=${() => (this._open ? this.close() : void this._show())}
      >
        <sl-icon name="plus-lg" aria-hidden="true"></sl-icon> Add
      </button>
      ${
        this._open
          ? html`<div
              class="menu"
              role="menu"
              aria-label="Add"
              @keydown=${this._onMenuKeydown}
            >
              <div class="menu-head" role="presentation">
                <b aria-live="polite"
                  >Add ${this._filter ? ' · ' + this._filter : ''}</b
                >
                <button
                  class="icon-button"
                  type="button"
                  aria-label="Close"
                  tabindex="-1"
                  @click=${() => this.close()}
                >
                  <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
                </button>
              </div>
              ${!matches.length ? html`<p role="status">No matches. Use Backspace to clear.</p>` : nothing}
              ${matches.map(
                (action) =>
                  html`<button
                    class="item"
                    type="button"
                    role="menuitem"
                    data-id=${action.id}
                    data-label=${action.label}
                    data-href=${action.href}
                    @pointerenter=${() => warmDestination(action.href)}
                    @focus=${() => warmDestination(action.href)}
                    @click=${() => this._choose(action)}
                  >
                    <sl-icon name=${action.icon} aria-hidden="true"></sl-icon>
                    <span class="grow"
                      ><span class="label">${action.label}</span
                      ><span class="meta">${action.consequence}</span></span
                    >
                  </button>`
              )}
              <button class="foot" type="button" @click=${() => this.close()}>
                Close
              </button>
            </div>`
          : nothing
      }`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'console-find-dialog': ConsoleFindDialog;
    'console-add-menu': ConsoleAddMenu;
  }
}
