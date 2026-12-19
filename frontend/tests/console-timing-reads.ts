/** In-memory evidence only. Never serialize requests, predicates, rows or cursors. */
import type { Page, Request } from '@playwright/test';
import { readSize } from '../src/console-timing';

type Fields = Record<string, unknown>;
type Phase =
  | 'source'
  | 'prime'
  | 'back'
  | 'intent'
  | 'visit'
  | 'page'
  | 'members'
  | 'sort'
  | 'return';
export type Boundary = { phase: Phase; at: number };

export interface Read {
  at: number;
  end: number;
  size: string;
  scope: string;
  filter: string;
  kind: string;
  since: string;
  overall: boolean;
  filtered: boolean;
  sort: string;
  group: string;
  cursor: string;
  next: string;
  shared: boolean;
  member: boolean;
  matched?: number;
  byKind?: number;
  counts: (number | undefined)[];
  ids: string[];
  keys: (string | number)[];
  invalid?: boolean;
}

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object')
    return Object.fromEntries(
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => [k, canonical(v)])
    );
  return value;
}

function totalOf(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
    ? value
    : undefined;
}

/** Each entry is built from a successful, finished response of the target API. */
export function projectRead(
  api: RegExp,
  request: Request,
  server: string | null | undefined,
  total: string | undefined,
  value: unknown,
  identity: number
): Read | undefined {
  const url = new URL(request.url());
  if (!url.pathname.startsWith('/api/v1/')) return;
  const path = url.pathname.slice('/api/v1/'.length).replace(/\/$/, '');
  const params = url.searchParams;
  const method = request.method();
  const post = method === 'POST';
  const session = path === 'sessions/query';
  const record = /^(audit-logs\/events|artifacts\/records)\/(page|count)$/.test(
    path
  );
  const member =
    /^(flows|runs)\/groups\/[^/]+\/[^/]+\/(?:flows|runs|count)$/.test(path);
  const resource = member
    ? path.split('/').slice(0, 2).join('/')
    : path === 'flows/count'
      ? 'flows/groups'
      : path === 'runs/count'
        ? 'runs/groups'
        : path.replace(/\/(counts?|page)$/, '');
  if (!api.test(resource) && !api.test(path)) return;
  if (session || record ? !post : method !== 'GET') return;
  if (path === 'mcp-servers/inventory') {
    if (server !== undefined) {
      if (
        !server ||
        params.get('server_id') !== server ||
        params.getAll('server_id').length !== 1 ||
        params.get('tools') !== 'true' ||
        params.getAll('tools').length !== 1 ||
        [...params.keys()].some(
          (k) =>
            ![
              'server_id',
              'tools',
              'sort',
              'limit',
              'cursor',
              'count',
            ].includes(k)
        )
      )
        return;
    } else if (params.has('server_id') || params.get('tools') === 'true')
      return;
  } else if (server !== undefined) return;

  const body: Fields = post ? request.postDataJSON() : {};
  const data = (value ?? {}) as Fields;
  const filters: Fields = { ...body };
  const criteria = { ...(body.filters as Fields | undefined) };
  const order = String(
    criteria.sort ?? body.sort ?? params.getAll('sort').join(',')
  );
  if (session) {
    delete criteria.sort;
    filters.filters = criteria;
    filters.query = String(body.query ?? '').trim();
    delete filters.cursor;
    delete filters.count_only;
    delete filters.limit;
  }
  const count =
    /\/counts?$/.test(path) ||
    (session && body.count_only === true) ||
    (path === 'mcp-servers/inventory' && params.get('count') === 'true');
  const size = count
    ? 'count'
    : session
      ? String(body.limit)
      : readSize(path, url, total);
  const flat = /^flows(\/summary)?$/.test(path);
  const inbox = resource === 'console/inbox';
  const waiting = inbox && (params.get('state') ?? 'waiting') === 'waiting';
  const group = member
    ? path.slice(0, path.lastIndexOf('/'))
    : (params.get('by') ?? '');
  const position = params.get('skip') ?? params.get('offset');
  const cursor = String(
    body.cursor ??
      params.get('cursor') ??
      (position === '0' ? null : position) ??
      ''
  );
  for (const key of new Set(params.keys())) {
    if (
      [
        'limit',
        'page_size',
        'sort',
        'cursor',
        'skip',
        'offset',
        'count',
      ].includes(key)
    )
      continue;
    if (key === 'by' && resource.endsWith('/groups')) continue;
    if (flat && key === 'include_stats') continue;
    // stats_since affects a status predicate but not an unfiltered row count.
    if (flat && key === 'stats_since' && !params.has('status')) continue;
    if (
      inbox &&
      ((key === 'range' && params.get(key) === '30d') ||
        (waiting && (key === 'state' || key === 'kind')))
    )
      continue;
    const values = params
      .getAll(key)
      .map((v) => (key === 'search' ? v.trim() : v));
    if (key === 'search' && values.length === 1 && !values[0]) continue;
    if (['status', 'type'].includes(key)) values.sort();
    filters['url.' + key] = values;
  }
  if (path === 'runs/groups' && data.as_of) filters['url.as_of'] = [data.as_of];
  const headers = request.headers();
  const scope = JSON.stringify([
    identity,
    headers['x-account-id'],
    headers['x-scope'],
    headers['x-preloop-account-id'],
    headers['x-preloop-scope'],
    data.account_id,
    data.scope,
  ]);
  const rows: Fields[] = Array.isArray(value)
    ? value
    : Array.isArray(data.items)
      ? data.items
      : [];
  const items = rows.slice(0, 50);
  const ids = items.map((row) => String(row.id ?? row.key ?? ''));
  const keys = items.map((row) =>
    session
      ? Date.parse(String(row.last_activity_at))
      : member && resource === 'runs/groups'
        ? Date.parse(String(row.start_time))
        : String(row.name ?? row.scope ?? '')
  );
  const end = Number(position ?? 0) + items.length;
  const numericTotal =
    total && /^\d+$/.test(total) ? totalOf(Number(total)) : undefined;
  const next = flat
    ? items.length === 50 && end < (numericTotal ?? Infinity)
      ? String(end)
      : ''
    : String(data.next_cursor ?? data.nextCursor ?? '');
  const timing = request.timing();
  const matched = flat
    ? numericTotal
    : inbox
      ? waiting
        ? (totalOf(data.waiting) ?? NaN) + (totalOf(data.mine) ?? NaN)
        : totalOf(data.decided)
      : totalOf(data.matched ?? data.total);
  const byKind = totalOf((data.by_kind as Fields | undefined)?.approvals);
  const mine = (data.mine_by_kind as Fields | undefined)?.approvals;
  return {
    at: timing.startTime,
    end: timing.startTime + timing.responseEnd,
    filter: JSON.stringify(canonical(filters)),
    scope,
    group,
    member,
    sort: order,
    since: params.get('stats_since') ?? '',
    kind: waiting ? (params.get('kind') ?? '') : '',
    filtered:
      (flat && Object.keys(filters).length > 0) ||
      (session &&
        (!!filters.query ||
          Object.keys(criteria).some((k) => k !== 'version'))),
    overall:
      (path === 'flows' && Object.keys(filters).length === 0) ||
      (session &&
        !filters.query &&
        !order &&
        Object.keys(criteria).every((k) => k === 'version')),
    shared:
      inbox &&
      method === 'GET' &&
      url.href === url.origin + '/api/v1/console/inbox/count',
    size,
    cursor,
    next,
    ids,
    keys,
    counts: items.map((row) => totalOf(row.flows ?? row.runs)),
    matched: totalOf(matched),
    byKind:
      byKind === undefined
        ? undefined
        : totalOf(byKind + (totalOf(mine ?? 0) ?? NaN)),
    invalid:
      [
        'limit',
        'cursor',
        'skip',
        'offset',
        'count',
        'by',
        'state',
        'kind',
        'range',
      ].some((key) => params.getAll(key).length > 1) ||
      (flat && size === '0') ||
      (size !== 'count' &&
        (rows.length > 50 ||
          !items.length ||
          (!!next && items.length !== 50))) ||
      (path === 'runs/groups' &&
        params.has('as_of') &&
        data.as_of !== params.get('as_of')),
  };
}

export function phaseAt(boundaries: Boundary[], at: number): Phase {
  return boundaries.findLast((b) => at >= b.at)?.phase ?? 'source';
}

export const orders: Record<string, string> = {
  Flows: 'flow',
  Runs: 'started',
  Sessions: 'last_activity',
  Tools: '-name',
  'Server tools': '-name',
  Budgets: '-scope',
};

function ordered(pages: Read[], name: string): boolean {
  const keys = pages.flatMap((p) => p.keys);
  const ids = pages.flatMap((p) => p.ids);
  const desc = orders[name].startsWith('-') || name === 'Sessions';
  return (
    keys.length > 0 &&
    keys.every((key, i) => {
      if ((typeof key === 'number' ? !Number.isFinite(key) : !key) || !ids[i])
        return false;
      if (!i) return true;
      const prior = keys[i - 1];
      if (key === prior) return ids[i - 1] > ids[i];
      return desc ? prior > key : prior < key;
    })
  );
}

/** A count covers a chain, never an unrelated filter or the next sort. */
export function auditReads(
  name: string,
  reads: Read[],
  boundaries: Boundary[],
  warm: boolean,
  hit: boolean,
  exercise: boolean,
  sort?: string
) {
  const issues = new Set<string>();
  const all = [...reads].sort((a, b) => a.at - b.at);
  const phase = (read: Read) => phaseAt(boundaries, read.at);
  const pick = (...phases: Phase[]) =>
    all.filter((r) => phases.includes(phase(r)));
  const visit = boundaries.find((b) => b.phase === 'visit')!.at;
  const inbox = name === 'Inbox' || name === 'Approvals';
  const same = (a: Read, b: Read) =>
    a.scope === b.scope && a.filter === b.filter;
  function chain(
    label: string,
    entries: Read[],
    more: boolean,
    order?: string
  ) {
    const pages = entries.filter((r) => r.size !== 'count');
    const first = pages[0];
    const counts = entries.filter((r) => r.size === 'count');
    if (
      !first ||
      (label === 'visit' && !['visit', 'intent'].includes(phase(first)))
    )
      issues.add(label + ' missing page refresh');
    if (!first || first.size !== '50')
      issues.add(label + ' first request did not ask for 50 rows');
    if (!first) {
      if (!counts.length) issues.add(label + ' missing independent count');
      return;
    }
    if (inbox && first.kind !== (name === 'Approvals' ? 'approvals' : ''))
      issues.add('wrong waiting list');
    if (first.cursor) issues.add(label + ' cursor did not reset');
    const used = new Set<string>();
    const ids = new Set<string>();
    for (const [index, page] of pages.entries()) {
      if (page.size !== '50') issues.add(label + ' page size is not 50');
      if (
        !same(first, page) ||
        first.sort !== page.sort ||
        first.group !== page.group ||
        first.since !== page.since ||
        first.kind !== page.kind
      )
        issues.add(label + ' page predicate changed');
      if (
        (index && pages[index - 1].next !== page.cursor) ||
        used.has(page.cursor) ||
        (page.next && (page.next === page.cursor || used.has(page.next)))
      )
        issues.add(label + ' broken cursor chain');
      used.add(page.cursor);
      for (const id of page.ids) {
        if (!id || ids.has(id))
          issues.add(label + ' duplicate or missing row identity');
        ids.add(id);
      }
    }
    const matches = (r: Read) =>
      r.size === 'count' &&
      !r.cursor &&
      !r.invalid &&
      same(first, r) &&
      (!r.group || r.group === first.group) &&
      first.member === r.member &&
      (!r.since || r.since === first.since) &&
      (!r.kind || r.kind === first.kind) &&
      r.matched !== undefined &&
      (name !== 'Approvals' || r.byKind !== undefined);
    // Waiting and its kind breakdown are the same aggregate the frame reads.
    const shared = inbox
      ? all.find((r) => r.shared && r.at < visit && matches(r))
      : undefined;
    const valid = counts.filter(
      (r) =>
        matches(r) &&
        (label !== 'visit' || ['visit', 'intent'].includes(phase(r)))
    );
    const count = valid[0] ?? shared;
    if (!count && !(first.member && name === 'Grouped Flows'))
      issues.add(label + ' missing independent count');
    // Filtered flat Flows and Sessions also request the unfiltered total.
    if (
      counts.some(
        (r) =>
          !matches(r) &&
          !(
            r.overall &&
            !r.invalid &&
            !r.cursor &&
            r.scope === first.scope &&
            r.matched !== undefined
          )
      )
    )
      issues.add(label + ' count predicate mismatch');
    if (
      counts.some((r, i) =>
        counts
          .slice(0, i)
          .some((other) => same(r, other) && r.sort === other.sort)
      )
    )
      issues.add(label + ' redundant count');
    const matched = name === 'Approvals' ? count?.byKind : count?.matched;
    const overall = counts.find((r) => r.overall);
    if (first.filtered && !overall)
      issues.add(label + ' missing overall count');
    if (
      overall?.matched !== undefined &&
      matched !== undefined &&
      overall.matched < matched
    )
      issues.add(label + ' overall count below matched count');
    if (
      matched !== undefined &&
      (!first.group || first.member) &&
      (ids.size > matched || (ids.size < matched && !pages.at(-1)?.next))
    )
      issues.add(label + ' count does not cover rows');
    if (more && first.next && pages.length < 2)
      issues.add(label + ' continuation not used');
    if (order && (first.sort !== order || !ordered(pages, name)))
      issues.add('wrong sorted order');
    return first;
  }
  const primed = warm ? chain('prime', pick('prime'), false) : undefined;
  if (warm && !hit) issues.add('missing scoped cache hit');
  const intent = pick('intent');
  // A refresh already in flight at activation may be shared. A completed
  // hover, a priming page or a late Back response cannot stand in for one.
  const grouped = name === 'Runs' || name === 'Grouped Flows';
  const refresh = [
    ...intent.filter((r) => r.end >= visit),
    ...pick('visit', 'page'),
  ];
  const active = grouped
    ? [...refresh, ...pick('members', 'sort')].filter((r) => !r.member)
    : refresh;
  const first = chain('visit', active, exercise);
  // The unfiltered Flows journey requests the last 30 days afresh on
  // entry. Only these two separate visits may have different cutoffs.
  // Counts, continuations, members and Back still match the exact instant.
  function defaultWindow(read: Read, start: Phase): boolean {
    const boundary = boundaries.find((b) => b.phase === start);
    const anchor = Date.parse(read.since) + 30 * 86400000;
    return (
      name === 'Grouped Flows' &&
      read.filter === JSON.stringify({ 'url.stats_since': [read.since] }) &&
      !!boundary &&
      anchor >= Math.floor(boundary.at) &&
      anchor <= read.at
    );
  }
  if (
    first &&
    warm &&
    (!primed ||
      primed.scope !== first.scope ||
      (primed.filter !== first.filter &&
        !(defaultWindow(primed, 'prime') && defaultWindow(first, 'intent'))) ||
      first.group !== primed.group ||
      first.sort !== primed.sort)
  )
    issues.add('prime and visit differ');
  if (
    first &&
    intent.some(
      (r) =>
        !same(first, r) ||
        (r.size !== 'count' &&
          (r.group !== first.group ||
            r.sort !== first.sort ||
            r.kind !== first.kind))
    )
  )
    issues.add('intent and visit differ');
  if (
    pick('prime', 'intent', 'visit', 'page', 'members', 'sort').some(
      (r) => r.invalid || (r.size !== 'count' && r.size !== '50')
    )
  )
    issues.add('invalid list read');
  if (exercise && grouped) {
    if (first?.group !== (name === 'Runs' ? 'flow' : 'preset'))
      issues.add('wrong group dimension');
    const members = pick('members').filter((r) => r.member);
    // Flows returns each group's size with the independent groups read.
    const member = chain('members', members, true);
    if (first && member) {
      const resource = name === 'Runs' ? 'runs' : 'flows';
      const group = first.ids.findIndex(
        (id) =>
          member.group ===
          resource + '/groups/' + first.group + '/' + encodeURIComponent(id)
      );
      const total = first.counts[group];
      if (
        !same(first, member) ||
        total === undefined ||
        total < member.ids.length ||
        (total > member.ids.length && !member.next)
      )
        issues.add('member group mismatch');
    }
  }
  if (sort) {
    const sorted = chain(
      'sort',
      pick('sort').filter((r) => r.member === grouped),
      true,
      sort
    );
    const before =
      name === 'Runs'
        ? pick('members').find((r) => r.member && r.size !== 'count')
        : first;
    if (
      !sorted ||
      !before ||
      before.sort === sorted.sort ||
      !same(before, sorted) ||
      before.group !== sorted.group
    )
      issues.add('sort did not reset the same list');
  }
  // Back may revalidate the last cached page instead of fetching the first
  // again. Check it against a known cursor without requiring another GET.
  if (
    exercise &&
    ['Runs', 'Grouped Flows', 'Flows', 'Sessions'].includes(name)
  ) {
    const restored = pick('return');
    const known = pick('visit', 'page', 'members', 'sort', 'intent');
    for (const read of restored) {
      if (
        read.invalid ||
        (read.size !== 'count' && read.size !== '50') ||
        !known.some(
          (previous) =>
            same(previous, read) &&
            read.group === previous.group &&
            read.sort === previous.sort &&
            read.cursor === previous.cursor &&
            read.size === previous.size
        )
      )
        issues.add('unmatched Back read');
    }
  }
  return [...issues];
}

/** Start listening before the shell: its exact waiting aggregate can be shared. */
export class ListVisit {
  readonly boundaries: Boundary[] = [];
  readonly reads: Read[] = [];
  readonly issues = new Set<string>();
  private pending = new Set<Promise<void>>();
  private failed: number[] = [];
  private identities = new Map<string, number>();
  server?: string | null;

  constructor(
    private page: Page,
    private api: RegExp,
    serverTools = false
  ) {
    if (serverTools) this.server = null;
    page.on('request', (request) => {
      if (!request.url().includes('/api/v1/')) return;
      let size: string;
      try {
        const candidate = projectRead(
          this.api,
          request,
          this.server,
          undefined,
          {},
          0
        );
        if (!candidate) return;
        size = candidate.size;
      } catch {
        this.issues.add('unreadable list request');
        return;
      }
      const task = this.observe(request, size).catch(() => {
        this.failed.push(request.timing().startTime);
      });
      this.pending.add(task);
      void task.then(() => this.pending.delete(task));
    });
  }

  private async observe(request: Request, size: string): Promise<void> {
    const response = await request.response();
    if (!response?.ok()) {
      this.failed.push(request.timing().startTime);
      return;
    }
    const total = response.headers()['x-total-count'];
    const identity = request.headers().authorization ?? '';
    if (!this.identities.has(identity))
      this.identities.set(identity, this.identities.size);
    const id = this.identities.get(identity)!;

    // A limit-zero count can have an empty body. Do not fetch a large
    // legacy response body when its requested page size already fails.
    const value =
      size === '50' || size === 'count' ? await response.json() : undefined;
    const read = projectRead(this.api, request, this.server, total, value, id);
    if (!read) return;
    if (this.reads.length >= 100) this.issues.add('list evidence overflow');
    else this.reads.push(read);
  }

  async mark(phase: Phase): Promise<void> {
    const at = await this.page.evaluate((visit) => {
      const now = performance.now();
      const input = performance.getEntriesByName('console-input')[0];
      return (
        performance.timeOrigin +
        (visit && input
          ? input.startTime - (window.consoleObservation?.delay ?? 0)
          : now)
      );
    }, phase === 'visit');
    this.boundaries.push({ phase, at });
  }

  async settle(): Promise<void> {
    // Bound a wait for the application's own pending reads.
    for (let i = 0; i < 50 && this.pending.size; i++)
      await this.page.waitForTimeout(20);
    if (this.pending.size) this.issues.add('unfinished list read');
    for (const start of this.failed) {
      const phase = phaseAt(this.boundaries, start);
      if (phase !== 'source' && phase !== 'back' && phase !== 'return')
        this.issues.add(phase + ' unsuccessful list read');
    }
  }

  /** Only fixed labels, bounded sizes and booleans may reach the report. */
  evidence(cacheHit?: boolean) {
    return {
      cacheHit,
      reads: [...this.reads]
        .sort((a, b) => a.at - b.at)
        .map((r) => ({
          phase: phaseAt(this.boundaries, r.at),
          size: r.size === 'count' ? 'count' : r.size === '50' ? 50 : 'other',
          continuation: !!r.cursor,
          more: !!r.next,
          member: r.member,
          shared: r.shared,
        })),
    };
  }

  pages(...phases: Phase[]): Read[] {
    return this.reads
      .filter(
        (r) =>
          r.size !== 'count' && phases.includes(phaseAt(this.boundaries, r.at))
      )
      .sort((a, b) => a.at - b.at);
  }
}
