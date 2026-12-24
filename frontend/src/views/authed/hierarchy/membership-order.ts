import type { Membership } from '../../../hierarchy-api';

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

/** An account whose parent this person cannot see. */
export function isOrphanMembership(
  membership: Membership,
  memberships: readonly Membership[]
): boolean {
  return (
    !!membership.parent_account_id &&
    !memberships.some((m) => m.account_id === membership.parent_account_id)
  );
}

export interface MembershipGroup {
  root: Membership;
  /** Every descendant the person belongs to, depth first. */
  children: Membership[];
  /** Levels below the root, per child account id (1 for a direct child). */
  depth: ReadonlyMap<string, number>;
}

/**
 * Group memberships by tree (a parent with its subaccounts under it, at any
 * depth) and put the most recently used first. Recency comes from this
 * browser's own switch history, then the server's `last_used_at`. A
 * subaccount whose parent the person is not a member of heads its own group.
 */
export function groupMemberships(
  memberships: readonly Membership[],
  localOrder: readonly string[] = []
): MembershipGroup[] {
  const rank = (m: Membership): number => {
    const local = localOrder.indexOf(m.account_id);
    if (local !== -1) return local;
    const at = m.last_used_at ? Date.parse(m.last_used_at) : NaN;
    // Server recency sorts after local history, newest first.
    return Number.isFinite(at) ? localOrder.length + 1e13 - at : Infinity;
  };
  const byRecency = (a: Membership, b: Membership) =>
    rank(a) - rank(b) || a.account_name.localeCompare(b.account_name);

  const ids = new Set(memberships.map((m) => m.account_id));
  const childrenOf = new Map<string, Membership[]>();
  for (const m of memberships) {
    if (m.parent_account_id && ids.has(m.parent_account_id)) {
      const list = childrenOf.get(m.parent_account_id) ?? [];
      list.push(m);
      childrenOf.set(m.parent_account_id, list);
    }
  }
  const roots = memberships.filter(
    (m) => !m.parent_account_id || !ids.has(m.parent_account_id)
  );
  const groups = roots.map((root) => {
    const children: Membership[] = [];
    const depth = new Map<string, number>();
    const seen = new Set([root.account_id]);
    const walk = (parentId: string, level: number) => {
      for (const child of [...(childrenOf.get(parentId) ?? [])].sort(
        byRecency
      )) {
        if (seen.has(child.account_id)) continue; // a cycle is a server bug
        seen.add(child.account_id);
        children.push(child);
        depth.set(child.account_id, level);
        walk(child.account_id, level + 1);
      }
    };
    walk(root.account_id, 1);
    return { root, children, depth };
  });
  const groupRank = (g: MembershipGroup) =>
    Math.min(rank(g.root), ...g.children.map(rank));
  return groups.sort(
    (a, b) =>
      groupRank(a) - groupRank(b) ||
      a.root.account_name.localeCompare(b.root.account_name)
  );
}

export interface MembershipRow {
  membership: Membership;
  /** 0 for a top-level account, 1 for its child, and so on. */
  depth: number;
  /**
   * One entry per level of indentation: does a connector line continue below
   * this row at that level? The last entry tells a middle child from the last.
   */
  rails: boolean[];
  /** False for a parent listed only because a child matches the search. */
  matches: boolean;
}

/**
 * The memberships as the rows of a tree: every parent directly above its
 * children, siblings by name, trees in the order of {@link groupMemberships}.
 * With a filter, matching accounts keep their parents so the place of a
 * match stays readable.
 */
export function membershipTree(
  memberships: readonly Membership[],
  localOrder: readonly string[] = [],
  matches: (membership: Membership) => boolean = () => true
): MembershipRow[] {
  const rows: MembershipRow[] = [];
  for (const { root, children } of groupMemberships(memberships, localOrder)) {
    // A group holds each account once, so walking it cannot loop.
    const visit = (
      membership: Membership,
      rails: boolean[]
    ): MembershipRow[] => {
      const below = children
        .filter((m) => m.parent_account_id === membership.account_id)
        .sort((a, b) => a.account_name.localeCompare(b.account_name))
        .map((child) => ({ child, rows: visit(child, []) }))
        .filter((branch) => branch.rows.length > 0);
      const self = matches(membership);
      if (!self && below.length === 0) return [];
      return [
        { membership, depth: rails.length, rails, matches: self },
        ...below.flatMap((branch, index) =>
          branch.rows.map((row) => ({
            ...row,
            depth: row.depth + 1,
            rails: [index < below.length - 1, ...row.rails],
          }))
        ),
      ];
    };
    rows.push(...visit(root, []));
  }
  return rows;
}
