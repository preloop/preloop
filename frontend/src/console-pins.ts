import { randomUuid } from './utils/random-uuid';
/** Personal shortcuts. Only a complete, validated descriptor crosses /me. */
import {
  INBOX_KINDS,
  INBOX_RANGES,
  INBOX_STATUSES,
  groupOf,
  inboxHref,
  type InboxFilters,
} from './console-inbox-item';
import choices, { defaults } from './console-pin-options';
import { currentConsoleSession } from './console-session';
import { Router } from './router';
import {
  takeInitialViews,
  subscribeConsolePreferences,
  getNavigation,
  getConsolePreferences,
  isNewConsole,
  refreshPersonalViews,
  updateConsolePreferences,
} from './utils/console-preferences';

export const PIN_LIMIT = 20;
export type PinPage = keyof typeof choices;
type Selection = Record<string, string>;
type Input = Record<string, unknown>;
export interface PinDescriptor {
  list: string;
  tab?: string | null;
  filters: Partial<Omit<InboxFilters, 'q' | 'state' | 'group'>> & {
    state?: InboxFilters['state'] | 'problems';
    options?: Selection;
  };
}
export interface PinnedView {
  id: string;
  name: string;
  href: string;
  summary: string;
  descriptor: PinDescriptor;
  page: PinPage | 'inbox';
}

// Label, canonical route, preference list, optional subtab. No user-supplied path.
const targets: Record<PinPage, [string, string, string?, string?]> = {
  activity: ['Activity', '', 'briefing', 'activity'],
  delivery: ['Delivery', '', 'briefing', 'delivery'],
  objects: ['Inventory', '', 'briefing', 'inventory'],
  map: ['Map', 'map'],
  sessions: ['Sessions', 'sessions'],
  agents: ['Agents', 'agents', 'agents', 'agents'],
  connections: ['Connections', 'agents/connections', 'agents', 'connections'],
  ci: ['CI identities', 'agents/connections/ci', 'agents', 'ci'],
  extensions: ['Extensions', 'agents/extensions'],
  people: ['People', 'people', 'people', 'members'],
  invitations: ['Invitations', 'people/invitations', 'people', 'invitations'],
  teams: ['Teams', 'people/teams', 'people', 'teams'],
  grants: ['Access', 'people/access', 'people', 'grants'],
  devices: ['Devices', 'devices'],
  tools: ['Tools', 'tools', 'tools', 'tools'],
  models: ['Models', 'models', 'models', 'models'],
  providers: ['Providers', 'models/providers', 'models', 'providers'],
  rules: ['Rules', 'rules', 'rules', 'rules'],
  'tools-seen': ['Tools seen', 'rules', 'rules', 'tools-seen'],
  'access-rules': ['Access rules', 'rules', 'rules', 'access-rules'],
  files: ['Policy file', 'rules/policy-file', 'rules', 'files'],
  'sensitive-data': [
    'Sensitive data',
    'rules/sensitive-data',
    'rules',
    'sensitive-data',
  ],
  workflows: ['Approval routes', 'inbox/approval-routes', 'rules', 'workflows'],
  sets: ['Tool sets', 'tools/tool-sets', 'tools', 'sets'],
  native: ['Native tools', 'tools/native', 'tools', 'native'],
  inventory: ['Compliance', 'reports/compliance', 'reports', 'inventory'],
  flows: ['Flows', 'flows'],
  proposals: ['Proposals', 'flows/proposals'],
  trackers: ['Trackers', 'flows/trackers', 'trackers', 'trackers'],
  projects: ['Projects', 'flows/trackers', 'trackers', 'projects'],
  issues: ['Issues', 'flows/trackers', 'trackers', 'issues'],
  pulls: ['Pull requests', 'flows/trackers', 'trackers', 'pulls'],
  similar: ['Similar issues', 'flows/trackers/issues', 'trackers', 'similar'],
  requirements: [
    'Issue compliance',
    'flows/trackers/issues/compliance',
    'trackers',
    'requirements',
  ],
  dependencies: [
    'Dependencies',
    'flows/trackers/issues/dependencies',
    'trackers',
    'dependencies',
  ],
  workers: ['Worker results', 'sessions/worker-results'],
  webhooks: ['Webhook deliveries', 'settings/integrations/webhooks'],
  runners: ['Runners', 'flows/runners'],
  runs: ['Runs', 'runs'],
  spend: ['Spend', 'spend', 'spend', 'spend'],
  gateway: ['Gateway', 'spend/gateway', 'spend', 'gateway'],
  budgets: ['Budgets', 'spend/budgets', 'spend', 'budgets'],
  audit: ['Audit log', 'audit', 'audit', 'events'],
  artifacts: ['Artifacts', 'audit/artifacts', 'audit', 'artifacts'],
  records: ['Records', 'audit/records', 'audit', 'records'],
  reports: ['Delivery', 'reports/delivery', 'reports', 'delivery'],
  weekly: ['Weekly review', 'reports/weekly-review', 'reports', 'weekly'],
  compliance: ['Compliance', 'reports/compliance', 'reports', 'compliance'],
  roles: ['Roles', 'people/roles'],
  chat: ['Chat', 'settings/integrations/chat'],
  subscriptions: ['Subscriptions', 'settings/account/subscriptions'],
  keys: ['API keys', 'settings/integrations/api-keys'],
};
const pages = Object.keys(targets) as PinPage[];
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const only = (input: object, keys: string[]): boolean =>
  Object.entries(input).every(([key, v]) => v == null || keys.includes(key));

/** Keep the Inbox's aliases and status vocabulary in one place. */
export function inboxPin(
  filters: Partial<Omit<InboxFilters, 'state'>> & {
    state?: InboxFilters['state'] | 'problems';
  }
): PinnedView | null {
  // A kind says which place it is in, so only the whole list needs a name.
  const problems =
    filters.state === 'problems' ||
    (filters.group === 'problems' &&
      !filters.kind &&
      filters.state !== 'decided');
  // The list of other people's requests is a look aside, not a saved view.
  if (filters.others) return null;
  const { range = '30d', kind, status, tool } = filters;
  const state = problems ? 'problems' : (filters.state ?? 'waiting');
  if (problems && kind) return null;
  const kindLabel = INBOX_KINDS.find(([value]) => kind === value)?.[1];
  const statusLabel = INBOX_STATUSES.find(([value]) => status === value)?.[1];
  if (
    !['waiting', 'decided', 'problems'].includes(state) ||
    // All time is a one-off look back, not a view the server keeps pinned.
    range === 'all' ||
    !INBOX_RANGES.includes(range) ||
    (kind != null && !kindLabel) ||
    (status != null && !statusLabel) ||
    (tool != null &&
      (typeof tool !== 'string' || !/^[a-zA-Z0-9_.:-]{1,255}$/.test(tool))) ||
    ((status || tool) &&
      (state !== 'decided' ||
        (kind && !['questions', 'approvals'].includes(kind))))
  )
    return null;
  const clean = {
    state,
    range,
    ...(kind && { kind }),
    ...(status && { status }),
    ...(tool && { tool }),
  };
  const href = inboxHref(
    problems
      ? { range, state: 'waiting', group: 'problems' }
      : { ...clean, state: state as InboxFilters['state'] }
  );
  return {
    page: 'inbox',
    name: 'Inbox',
    id: href,
    href,
    descriptor: { list: 'inbox', filters: clean },
    summary: [
      state === 'decided'
        ? 'Decided'
        : problems || (kind && groupOf(kind) === 'problems')
          ? 'Problems'
          : 'Requests',
      kind === 'failures' ? 'Failures' : (kindLabel ?? 'All kinds'),
      statusLabel,
      tool,
      range,
    ]
      .filter(Boolean)
      .join(' · '),
  };
}

function normalize(rule: string, input: unknown): string | null {
  const values = Array.isArray(input) ? input : [input];
  if (!values.every((v) => ['string', 'number', 'boolean'].includes(typeof v)))
    return null;
  const words = rule.split(' ');
  const mode = words[0];
  const multi = mode === '*' || mode === '+';
  const parts = multi ? values.join(',').split(',') : values.map(String);
  if (!parts.length || parts.length > (multi ? 20 : 1)) return null;
  for (const part of parts) {
    if (mode === 'score') {
      if (!/^(0(\.[0-9]{1,3})?|1(\.0{1,3})?)$/.test(part)) return null;
      return String(Number(part));
    } else if (mode === 'requirement') {
      if (!/^[a-zA-Z0-9_.-]{1,64}$/.test(part)) return null;
    } else if (mode === 'minutes') {
      if (!/^[1-9][0-9]{0,6}$/.test(part) || Number(part) > 5256000)
        return null;
    } else if (
      !part ||
      !(
        (words.includes(part) && !/^[*+@]/.test(part)) ||
        (words[words.length - 1]?.startsWith('@') && uuid.test(part))
      )
    )
      return null;
  }
  if (
    mode === '+' &&
    new Set(parts.map((p) => p.replace(/^-/, ''))).size !== parts.length
  )
    return null;
  return (mode === '*' ? [...new Set(parts)].sort() : parts).join(',');
}

function words(value: string): string {
  const text = value.replace(/[_-]/g, ' ').toLowerCase();
  return text[0].toUpperCase() + text.slice(1);
}
function label(key: string, value: string): string {
  if (key === 'relative_minutes') {
    const n = Number(value);
    return n === 1440
      ? '24h'
      : n === 525600
        ? '1y'
        : n % 1440 === 0
          ? n / 1440 + 'd'
          : n + ' min';
  }
  if (key === 'prompt') return 'Selected requirement';
  if (key === 'failed') return 'Failed only';
  if (key === 'threshold') return 'Similarity ' + value;
  if ((key === 'range' || key === 'window') && value === 'any')
    return 'All time';
  if (key === 'days') return value === 'all' ? 'All time' : value + 'd';
  if (key === 'range' && value === 'period') return 'Budget period';
  if (key === 'range' && value === 'all') return 'All time';
  if (key === 'range' && value === 'this-month') return 'This month';
  if (key === 'range' && value === 'today') return 'Today';
  if (key === 'window' || key === 'range')
    return value.replace(/^last-(\d+)$/, '$1d').replace(/^last-/, '');
  if (key === 'idle') return value === '1' ? 'Include idle' : 'Hide idle';
  if (key === 'descending' || key === 'desc') return 'Descending';
  if (key === 'skipped') return 'Hide skipped';
  if (key === 'group')
    return value === 'true'
      ? 'Grouped'
      : value === 'none'
        ? 'Ungrouped'
        : 'By ' + words(value).toLowerCase();
  if (value === 'true' || value === '1') return words(key);
  if (key === 'scope' && value === 'all') return 'All tools';
  if (key === 'view' && value === 'canvas') return 'Map view';
  if (key === 'direction') return value === 'asc' ? 'Ascending' : 'Descending';
  if (key === 'view') return words(value) + ' view';
  if (key === 'order' && value === 'pending') return 'Waiting first';
  if (key === 'sort' && value === 'live') return 'Live first';
  if (key === 'sort' && value === '-seen') return 'Recently seen';
  if (key === 'sort' && value === '-started') return 'Newest first';
  return value
    .split(',')
    .map((part) => {
      if (uuid.test(part))
        return 'Selected ' + words(key.replace(/_id$/, '')).toLowerCase();
      if (key === 'sort' || key === 'mcp_sort')
        return (
          'Sort by ' +
          words(part.replace(/^-/, '')).toLowerCase() +
          (part.startsWith('-') ? ' ↓' : '')
        );
      return words(part);
    })
    .join(', ');
}

/** Build from the list's applied criteria, never location.search or a row.
 * Unknown predicates refuse the whole view. Only search words are disposable.
 */
export function listPin(page: PinPage, input: Input): PinnedView | null {
  const rules: Record<string, string> = choices[page];
  const [name, path, list = page, tab] = targets[page];
  const options: Selection = {};
  const query = new URLSearchParams();
  const fallback: Partial<Record<PinPage, Selection>> = defaults;
  input = { ...fallback[page], ...input };
  for (const key of Object.keys(input).sort()) {
    const raw = input[key];
    if (
      raw == null ||
      raw === '' ||
      raw === false ||
      (Array.isArray(raw) && !raw.length)
    )
      continue;
    if (!Object.prototype.hasOwnProperty.call(rules, key)) return null;
    const value = normalize(rules[key], raw);
    if (value === null) return null;
    options[key] = value;
    if (
      (page === 'artifacts' && key === 'kind') ||
      (page === 'audit' && ['outcome', 'event_type'].includes(key))
    ) {
      for (const item of value.split(',')) query.append(key, item);
    } else if (page === 'invitations' && key === 'state' && value === 'all')
      query.set(key, '');
    else
      query.set(
        key,
        key === 'state'
          ? value
              .replace('At_limit', 'At limit')
              .replace('Needs_review', 'Needs review')
              .replace('Needs_setup', 'Needs setup')
          : value
      );
  }
  if (page === 'tools-seen' || page === 'access-rules') query.set('tab', page);
  if (list === 'briefing' && tab) query.set('section', tab);
  if (page === 'objects' && !(options.tab && options.sort && options.direction))
    return null;
  if (page === 'delivery' && options.kind && options.outcome_id) return null;
  if (
    page === 'devices' &&
    (options.view === 'canvas'
      ? !(options.window && options.idle && Object.keys(options).length === 3)
      : options.window || options.idle)
  )
    return null;
  let route = path;
  if (page === 'issues' || page === 'projects' || page === 'pulls') {
    if (!options.tracker || (page !== 'projects' && !options.project))
      return null;
    route += '/' + options.tracker;
    query.delete('tracker');
    query.set('tab', page === 'pulls' ? 'pull-requests' : page);
  }
  if (
    ['similar', 'requirements', 'dependencies'].includes(page) &&
    !options.projects
  )
    return null;
  if (page === 'requirements' && !options.prompt) return null;
  if (
    options.subject_id &&
    !['user', 'managed_agent', 'team', 'ai_model'].includes(
      options.subject_type
    )
  )
    return null;
  if (page === 'compliance' && options.control === 'Device_reporting')
    query.set('control', 'Device reporting');
  const href =
    '/console' + (route ? '/' + route : '') + (query.size ? '?' + query : '');
  return {
    page,
    name,
    href,
    id: href,
    summary:
      Object.entries(options)
        .map(([k, v]) => label(k, v))
        .join(' · ') || 'All',
    descriptor: { list, ...(tab && { tab }), filters: { options } },
  };
}

/** Validate a whole server response, including data from older installations. */
export function parsePin(value: PinDescriptor): PinnedView | null {
  if (
    !value ||
    typeof value !== 'object' ||
    !only(value, ['list', 'tab', 'filters'])
  )
    return null;
  const f = value.filters;
  if (!f || typeof f !== 'object' || Array.isArray(f)) return null;
  if (value.list === 'inbox') {
    if (
      value.tab != null ||
      !only(f, ['state', 'range', 'kind', 'status', 'tool', 'options']) ||
      (f.options && Object.keys(f.options).length)
    )
      return null;
    return inboxPin(f);
  }
  const page = pages.find((p) => {
    const [, , list = p, tab] = targets[p];
    return list === value.list && (value.tab ?? undefined) === tab;
  });
  return page &&
    only(f, ['options']) &&
    f.options &&
    typeof f.options === 'object' &&
    !Array.isArray(f.options) &&
    Object.values(f.options).every((v) => typeof v === 'string' && v)
    ? listPin(page, f.options)
    : null;
}

export function pinsAvailable(): boolean {
  const session = currentConsoleSession();
  const current = getConsolePreferences();
  return (
    !!current.pin_scope &&
    !!session?.enabled &&
    watches.get(session.cache)?.ready !== false &&
    isNewConsole() &&
    !current.impersonating &&
    current.scope === session.cache.scope.scope &&
    !!current.revision &&
    Array.isArray(current.pins)
  );
}

export function readPins(): PinnedView[] {
  if (!pinsAvailable()) return [];
  const pins = new Map<string, PinnedView>();
  for (const stored of getConsolePreferences().pins!.slice(-PIN_LIMIT)) {
    const pin = parsePin(stored);
    if (!pin) continue;
    pins.delete(pin.id);
    pins.set(pin.id, pin);
  }
  return [...pins.values()];
}

/** Replace the exact visible order. A conflict refreshes without retrying. */
export async function savePin(pin: PinnedView, remove: boolean): Promise<void> {
  const cache = currentConsoleSession()?.cache;
  const current = getConsolePreferences();
  const pins = readPins();
  if (
    !cache ||
    !pinsAvailable() ||
    pins.length !== current.pins?.length ||
    remove !== pins.some((p) => p.id === pin.id)
  )
    throw new Error('Refresh your pinned views.');
  if (!remove && pins.length >= PIN_LIMIT)
    throw new Error('Unpin a view before saving another.');
  const next = remove ? pins.filter((p) => p.id !== pin.id) : [...pins, pin];
  try {
    await updateConsolePreferences({ pins: next.map((p) => p.descriptor) });
    if (
      cache.disposed ||
      current.pin_scope !== getConsolePreferences().pin_scope ||
      !pinsAvailable() ||
      readPins().some((p) => p.id === pin.id) === remove
    )
      throw new Error();
  } catch {
    if (!cache.disposed) {
      const abort = new AbortController();
      const off = cache.onDispose(() => abort.abort());
      try {
        await refreshPersonalViews(abort.signal);
      } catch {
        /* Report the refusal below. */
      } finally {
        off();
      }
    }
    throw new Error(
      'Could not confirm the change. Check your views and try again.'
    );
  }
}

// A pin is a new visit. Do not clear Home, unrelated lists or pending writes.
const resources: Partial<Record<PinnedView['page'], string>> = {
  activity: 'console.briefing.activity',
  delivery: 'console.briefing.delivery',
  objects: 'console.briefing.inventory',
  subscriptions: 'seats',
  records: 'audit',
  issues: 'work.issues',
  projects: 'work.trackers',
  pulls: 'work.pulls',
  similar: 'work.issues',
  requirements: 'work.issues',
  dependencies: 'work.issues',
  webhooks: 'webhook-deliveries',
  inbox: 'console.inbox',
  map: 'console.map',
  agents: '/agents/directory',
  connections: '/agents/connections',
  extensions: '/agents/discovery-extensions/directory',
  'tools-seen': '/tools/registry/directory',
  'access-rules': '/policies/access-directory',
  files: '/policies/history',
  'sensitive-data': '/policies/sensitive-data/directory',
  ci: '/ci-identities/directory',
  invitations: 'people',
  teams: 'team-directory',
  grants: 'access-directory',
  tools: '/mcp-servers/inventory',
  providers: 'models',
  proposals: 'flow-proposals',
  keys: 'api-keys',
  sets: '/tool-sets/directory',
  inventory: 'reports',
  trackers: 'work.trackers',
  native: '/console/rules/directory',
  rules: '/console/rules/index',
  workflows: '/console/rules/directory',
  gateway: 'traffic',
  weekly: 'reports',
  compliance: 'reports',
  artifacts: 'audit.files',
};

export async function openPin(
  pin: PinnedView,
  signal: AbortSignal
): Promise<boolean> {
  const session = currentConsoleSession();
  const start = location.href;
  const scope = getConsolePreferences().pin_scope;
  if (
    !session ||
    !pinsAvailable() ||
    !(await refreshPersonalViews(signal)) ||
    signal.aborted ||
    location.href !== start ||
    session.cache !== currentConsoleSession()?.cache ||
    getConsolePreferences().pin_scope !== scope
  )
    return false;
  const selected = readPins().find((p) => p.id === pin.id);
  if (!selected) return false;
  session.cache.invalidateList(resources[selected.page] ?? selected.page);
  if (selected.page === 'objects')
    session.cache.invalidateList('console.briefing.inventory/page');
  const marker = randomUuid();
  history.replaceState({ ...history.state, pinReturn: marker }, '');
  returning.set(session.cache, { marker, id: pin.id, scope });
  return Router.go(selected.href);
}

// Keep filter identity out of history. A fresh read must still contain the
// same view before a Back visit can expand the disclosure or restore focus.
const returning = new WeakMap<
  object,
  { marker: string; id: string; scope?: string | null }
>();
export function returningPin(): string | undefined {
  const cache = currentConsoleSession()?.cache;
  const target = cache && returning.get(cache);
  if (
    !cache ||
    !target ||
    !pinsAvailable() ||
    target.marker !== history.state?.pinReturn
  )
    return;
  returning.delete(cache);
  if (target.scope === getConsolePreferences().pin_scope) return target.id;
}

interface PinWatch {
  ready: boolean;
  listeners: Set<() => void>;
  stop: () => void;
}
const watches = new WeakMap<object, PinWatch>();
/** When the pins of a scope were last read, for the next page to reuse. */
const verified = new WeakMap<object, { at: number; revision?: string }>();
const PIN_REFRESH_MS = 60_000;

/** One revalidation per mounted collection, even with multiple filter bars. */
export function watchPins(changed: () => void): () => void {
  const session = currentConsoleSession();
  if (!session?.enabled || !isNewConsole()) return () => {};
  const { cache } = session;
  function bind(watch: PinWatch): () => void {
    watch.listeners.add(changed);
    return () => {
      watch.listeners.delete(changed);
      if (!watch.listeners.size) watch.stop();
    };
  }
  const active = watches.get(cache);
  if (active) {
    changed();
    return bind(active);
  }
  const listeners = new Set<() => void>();
  const update = () => listeners.forEach((listener) => listener());
  let request: AbortController | undefined;
  let revision = getNavigation()?.permission_revision;
  const refresh = async () => {
    if (cache.disposed || document.hidden || !isNewConsole()) return;
    request?.abort();
    request = new AbortController();
    const { signal } = request;
    const read = await refreshPersonalViews(signal);
    if (signal.aborted || cache.disposed) return;
    if (read) verified.set(cache, { at: Date.now(), revision });
    else verified.delete(cache);
    if (watch.ready) return;
    watch.ready = true;
    update();
  };
  const unsubscribe = subscribeConsolePreferences(() => {
    const next = getNavigation()?.permission_revision;
    if (next !== revision) {
      const initial = revision === undefined;
      revision = next;
      if (!initial) {
        watch.ready = false;
        void refresh();
      }
    }
    update();
  });
  const storage = (event: StorageEvent) => {
    if (event.key === 'preloop.console.changed') void refresh();
  };
  // Moving between pages must not read the same pins again. A page mounted
  // from an earlier read renews it when that read would have been renewed.
  const saved = verified.get(cache);
  const known = !!saved && saved.revision === revision;
  const age = known ? Date.now() - saved.at : 0;
  let interval: number | undefined;
  const first = window.setTimeout(
    () => {
      void refresh();
      interval = window.setInterval(refresh, PIN_REFRESH_MS);
    },
    Math.max(0, PIN_REFRESH_MS - age)
  );
  document.addEventListener('visibilitychange', refresh);
  window.addEventListener('focus', refresh);
  window.addEventListener('storage', storage);
  const stop = () => {
    request?.abort();
    window.clearTimeout(first);
    window.clearInterval(interval);
    document.removeEventListener('visibilitychange', refresh);
    window.removeEventListener('focus', refresh);
    window.removeEventListener('storage', storage);
    unsubscribe();
    off();
    watches.delete(cache);
  };
  const off = cache.onDispose(() => {
    stop();
    update();
  });
  const watch: PinWatch = { listeners, stop, ready: known };
  watches.set(cache, watch);
  const unbind = bind(watch);
  if (takeInitialViews() && !known) {
    watch.ready = true;
    verified.set(cache, { at: Date.now(), revision });
  }
  if (watch.ready) changed();
  else void refresh();
  return unbind;
}
