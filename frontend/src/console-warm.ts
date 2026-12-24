import { legacyConsolePath } from './console-route-aliases';
import { currentConsoleSession, type ConsoleSession } from './console-session';

/** A pointer that only passes over a link leaves it sooner than this. */
export const WARM_DWELL_MS = 80;

type Warm = (session: ConsoleSession) => unknown;

/**
 * The first page read of each main page. Every reader checks the permission
 * its page checks and uses the page's own cache key, so the visit paints from
 * the cache or joins the read under way.
 */
const readers: Record<string, () => Promise<Warm>> = {
  '/console/inbox': () =>
    import('./views/authed/inbox-view').then((m) => m.warmInbox),
  '/console/agents': () =>
    import('./views/authed/agent-inventory').then((m) => m.warmAgents),
  '/console/people': () =>
    import('./views/authed/members-view').then((m) => m.warmPeople),
  '/console/devices': () =>
    import('./views/authed/device-coverage').then((m) => m.warmDevices),
  '/console/tools': () =>
    import('./components/server-inventory').then((m) => m.warmTools),
  '/console/models': () =>
    import('./views/authed/model-providers').then((m) => m.warmModels),
  '/console/rules': () =>
    import('./components/rule-directory').then((m) => m.warmRules),
  '/console/flows': () =>
    import('./views/authed/paged-flows').then(
      (m) => (session) => m.warmFlowsList(session)()
    ),
  '/console/flows/proposals': () =>
    import('./views/authed/flow-decisions').then((m) => m.warmFlowDecisions),
  '/console/settings/flows': () =>
    import('./views/authed/flow-decisions').then((m) => m.warmFlowSettings),
  '/console/runs': () =>
    import('./views/authed/grouped-runs').then((m) => m.warmRuns),
  '/console/sessions': () =>
    import('./views/authed/sessions-collection').then((m) => m.warmSessions),
  '/console/audit': () =>
    import('./views/authed/audit-view').then((m) => m.warmAudit),
  '/console/spend': () =>
    import('./views/authed/spend-console').then((m) => m.warmSpend),
};

/** The pages the sidebar opens, in its own order. */
export const MAIN_PAGES = [
  '/console',
  ...Object.keys(readers).filter(
    (path) => path !== '/console/flows/proposals' && !path.includes('settings')
  ),
];

function readerFor(href: string): (() => Promise<Warm>) | undefined {
  let url: URL;
  try {
    url = new URL(href, window.location.origin);
  } catch {
    return;
  }
  // A link with a selection reads something else. Its page starts that read.
  if (url.origin !== window.location.origin || url.search) return;
  const path = url.pathname.replace(/(.)\/$/, '$1');
  if (path === '/console/runtime-sessions') return readers['/console/sessions'];
  return readers[path] ?? readers[legacyConsolePath(path)];
}

/**
 * Reads a page ahead when a person rests on its link.
 *
 * The API is the scarce resource here, so a sweep over the sidebar reads
 * nothing, one read runs at a time with only the latest link waiting behind
 * it, and whatever has not started is dropped when the scope changes.
 */
export class LinkWarmer {
  private timer?: number;
  private running = false;
  private next?: { load: () => Promise<Warm>; cache: object };

  /** The pointer or the keyboard focus reached this link. */
  readonly rest = (href: string): void => {
    // Also drops the link still queued: the pointer is no longer there.
    this.leave();
    const session = currentConsoleSession();
    const load = readerFor(href);
    if (!load || !session?.enabled) return;
    const { cache } = session;
    this.timer = window.setTimeout(() => {
      this.next = { load, cache };
      void this.run();
    }, WARM_DWELL_MS);
  };

  /** The pointer left before resting, or the page is going away. */
  readonly leave = (): void => {
    window.clearTimeout(this.timer);
    this.next = undefined;
  };

  /** A read ahead is under way. */
  get busy(): boolean {
    return this.running;
  }

  private async run(): Promise<void> {
    if (this.running) return;
    this.running = true;
    try {
      while (this.next) {
        const { load, cache } = this.next;
        this.next = undefined;
        // The page itself reports a failed read and offers Retry.
        await load()
          .then((warm) => {
            const session = currentConsoleSession();
            if (session?.enabled && session.cache === cache)
              return warm(session);
          })
          .catch(() => undefined);
      }
    } finally {
      this.running = false;
    }
  }
}

/** Load page modules one by one while the browser has nothing else to do. */
export function loadWhenIdle(loads: readonly (() => void)[]): () => void {
  const connection = (navigator as { connection?: { saveData?: boolean } })
    .connection;
  if (connection?.saveData) return () => {};
  const rest = [...loads];
  let handle: number | undefined;
  const idle = 'requestIdleCallback' in window;
  const step = (): void => {
    rest.shift()?.();
    if (rest.length) schedule();
  };
  const schedule = (): void => {
    handle = idle
      ? window.requestIdleCallback(step)
      : window.setTimeout(step, 200);
  };
  if (rest.length) schedule();
  return () => {
    rest.length = 0;
    if (handle === undefined) return;
    if (idle) window.cancelIdleCallback(handle);
    else window.clearTimeout(handle);
  };
}
