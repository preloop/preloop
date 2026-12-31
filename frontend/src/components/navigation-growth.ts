import {
  revealableEntries,
  type RevealableEntry,
} from '../utils/console-preferences';
import { OUTCOME_CARDS } from '../utils/plan-catalogue';
import type { OutcomeChoice } from '../console-plan-api';
import type { NavEntry, NavEntryId } from './console-navigation';
import { legacyConsolePath } from '../console-route-aliases';

export type Revealable = RevealableEntry;
/** An outcome's starting set comes from its Start card: one table, not two. */
export type Outcome = OutcomeChoice;

/**
 * A person who cannot set the account up starts here and grows from their
 * own work. The account's outcomes describe what others chose.
 */
export const PERSONAL_START: readonly Revealable[] = [
  'agents',
  'tools',
  'sessions',
];

/** The server projects existence over readable sources in one scoped read. */
export interface NavigationMask {
  outcomes?: readonly string[];
  /** `personal` when the person cannot set the account up. */
  basis?: 'account' | 'personal';
  scope: string;
  children: Partial<Record<NavEntryId, string[]>>;
  exists: Partial<Record<NavEntryId, boolean>>;
}

interface SavedNavigation {
  scope: string;
  revealed: readonly string[];
  /** Entries the person moved to More. Missing in rows saved before it. */
  hidden?: readonly string[];
  show_everything: boolean;
}

export interface Sidebar {
  visible: NavEntry[];
  dormant: (NavEntry & { id: Revealable })[];
  additions: Revealable[];
  owner: NavEntryId | null;
}

function revealable(entry: NavEntry): entry is NavEntry & { id: Revealable } {
  return revealableEntries.some((id) => id === entry.id);
}

/** Group permissions apply to children, including detail and legacy routes. */
function child(id: NavEntryId, href: string): string {
  // A section link such as `account?tab=sso` belongs to its page's child.
  const path = legacyConsolePath(href.split(/[?#]/)[0]!);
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

const AUDIT_LOG = '/console/audit';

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
  // Records and Artifacts have their own permissions. Without the audit log
  // itself, the entry carries the name of the page it opens.
  const label =
    entry.id === 'audit' && !links.some((link) => link.href === AUDIT_LOG)
      ? links[0].label
      : entry.label;
  return { ...entry, label, href, links };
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
  const chosen = new Set<string>([
    ...(current.outcomes ?? []),
    ...(mask.outcomes ?? []),
  ]);
  const selected = new Set<string>(
    mask.basis === 'personal'
      ? PERSONAL_START
      : OUTCOME_CARDS.filter((card) => chosen.has(card.choice)).flatMap(
          (card) => card.reveals
        )
  );
  const entries = permittedEntries(tree, mask);
  const visible = new Set<NavEntryId>();
  for (const entry of entries) {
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
    // A moved entry stays under More whatever the evidence, an outcome or
    // a visit says; only Pin brings it back. Show everything shows it
    // without clearing it.
    if (revealable(entry) && saved.hidden?.includes(entry.id)) {
      continue;
    }
    if (revealable(entry) && !saved.revealed.includes(entry.id)) {
      if (
        current.pending?.has(entry.id) ||
        mask.exists[entry.id] ||
        selected.has(entry.id) ||
        result.owner === id
      ) {
        result.additions.push(entry.id);
      } else {
        continue;
      }
    }
    visible.add(id);
    // Models precedes Flows in the tree. Reveal it for the actual Flows
    // page only, without turning that relationship into a saved preference.
    if (
      id === 'flows' &&
      entry.href === '/console/flows' &&
      !saved.hidden?.includes('models')
    ) {
      visible.add('models');
    }
  }
  for (const entry of entries) {
    if (!saved.show_everything && revealable(entry) && !visible.has(entry.id)) {
      result.dormant.push(entry);
    } else {
      result.visible.push(entry);
    }
  }
  return result;
}
