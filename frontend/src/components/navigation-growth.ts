import { OUTCOME_CARDS } from '../utils/plan-catalogue';
import type { NavEntry, NavEntryId } from './console-navigation';
import { legacyConsolePath } from '../console-route-aliases';

export const purposes = {
  agents: 'Whatever acts through Preloop, with its connections and extensions.',
  people: 'Members, teams, roles and what each may reach.',
  devices: 'Machines that run agents, and which are covered.',
  tools: 'MCP servers, tool sets and native tools.',
  models: 'Models and providers agents may call.',
  rules: 'What is allowed, held for approval or denied, and who is asked.',
  flows: 'Agents that run on an event, with their trackers and runners.',
  runs: 'Every flow run, grouped by flow, outcome or cause.',
  sessions: 'Every agent session, live and past.',
  spend: 'What it cost, budgets and gateway traffic.',
  reports: 'Delivery, weekly review and compliance.',
} as const;
export type Revealable = keyof typeof purposes;

const outcomes = {
  tools: ['agents', 'tools', 'rules'],
  review: ['flows', 'runs', 'spend'],
  control: ['agents', 'devices', 'rules', 'sessions'],
  flows: ['flows', 'runs'],
  team: [
    'agents',
    'people',
    'devices',
    'rules',
    'flows',
    'runs',
    'spend',
    'reports',
  ],
} as const satisfies Record<string, readonly Revealable[]>;
export type Outcome = keyof typeof outcomes;

/** The server projects existence over readable sources in one scoped read. */
export interface NavigationMask {
  outcomes?: readonly string[];
  scope: string;
  children: Partial<Record<NavEntryId, string[]>>;
  exists: Partial<Record<NavEntryId, boolean>>;
}

interface SavedNavigation {
  scope: string;
  revealed: readonly string[];
  show_everything: boolean;
}

export interface Sidebar {
  visible: NavEntry[];
  dormant: (NavEntry & { id: Revealable })[];
  additions: Revealable[];
  owner: NavEntryId | null;
}

function revealable(entry: NavEntry): entry is NavEntry & { id: Revealable } {
  return entry.id in purposes;
}

/** Group permissions apply to children, including detail and legacy routes. */
function child(id: NavEntryId, href: string): string {
  const path = legacyConsolePath(href);
  switch (id) {
    case 'people':
      if (path === '/console/settings/roles') return 'roles';
      if (path === '/console/settings/teams') return 'teams';
      if (path === '/console/settings/invitations') return 'invitations';
      if (path === '/console/settings/access-grants') return 'grants';
      return 'members';
    case 'flows':
      if (/^\/console\/(trackers|issues)(\/|$)/.test(path)) return 'trackers';
      if (path === '/console/settings/runners') return 'runners';
      return 'flows';
    case 'audit':
      if (path === '/console/settings/records') return 'records';
      if (path === '/console/artifacts') return 'artifacts';
      return 'events';
    case 'reports':
      if (path === '/console/settings/compliance') return 'compliance';
      if (path.startsWith('/console/governance')) return 'weekly';
      return 'delivery';
    case 'settings':
      return /^\/console\/settings\/(account|plan)$/.test(path)
        ? 'account'
        : 'personal';
    case 'inbox':
      return path.startsWith('/console/approval') ? 'approvals' : 'attention';
    case 'home':
      return 'briefing';
    default:
      return id;
  }
}

/** Intersect the locally mounted links with the effective membership's mask. */
function permitted(entry: NavEntry, mask: NavigationMask): NavEntry | null {
  const allowed = mask.children?.[entry.id];
  if (!allowed?.length) return null;
  if (!entry.links.length)
    return allowed.includes(child(entry.id, entry.href)) ? entry : null;
  const links = entry.links.filter((link) =>
    allowed.includes(child(entry.id, link.href))
  );
  if (!links.length) return null;
  const href =
    links.find((link) => link.href === entry.href)?.href ??
    (entry.id === 'settings' ? '/console/settings/personal' : links[0].href);
  return { ...entry, href, links };
}

/** Find and Add include permitted entries even when the sidebar puts them in More. */
export function permittedEntries(
  entries: readonly NavEntry[],
  mask: NavigationMask | null
): NavEntry[] {
  return mask ? entries.flatMap((entry) => permitted(entry, mask) ?? []) : [];
}

/**
 * Partition the tree without reordering it. Only positive evidence and
 * successful visits enter the saved union. Pins already come from the store.
 */
export function growNavigation(
  tree: readonly NavEntry[],
  mask: NavigationMask | null,
  saved: SavedNavigation,
  current: {
    owner?: NavEntryId | null;
    path?: string;
    outcomes?: readonly Outcome[];
    pending?: ReadonlySet<Revealable>;
  } = {}
): Sidebar {
  const result: Sidebar = {
    visible: [],
    dormant: [],
    additions: [],
    owner: null,
  };
  if (!mask || !saved.scope || mask.scope !== saved.scope) return result;
  const selected = new Set([
    ...(current.outcomes?.flatMap((key) => outcomes[key]) ?? []),
    ...OUTCOME_CARDS.filter((card) =>
      mask.outcomes?.includes(card.choice)
    ).flatMap((card) => card.reveals),
  ]);
  for (const candidate of tree) {
    const entry = permitted(candidate, mask);
    if (!entry) continue;
    const { id } = entry;
    if (id === current.owner && current.path) {
      const key = child(id, current.path);
      if (
        mask.children[id]?.includes(key) &&
        (!entry.links.length ||
          entry.links.some((link) => child(id, link.href) === key))
      ) {
        result.owner = id;
      }
    }
    if (revealable(entry) && !saved.revealed.includes(entry.id)) {
      if (
        current.pending?.has(entry.id) ||
        mask.exists[entry.id] ||
        selected.has(entry.id) ||
        result.owner === id
      ) {
        result.additions.push(entry.id);
      } else if (!saved.show_everything) {
        result.dormant.push(entry);
        continue;
      }
    }
    result.visible.push(entry);
  }
  return result;
}
