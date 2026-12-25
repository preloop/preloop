import type { BriefingRange, BriefingSectionId } from '../console-briefing-api';
import { currentConsoleSession } from '../console-session';
import { randomUuid } from './random-uuid';

interface ReturnLink {
  hosts: string[];
  section?: string;
  destination: string;
  top: number;
}

export interface BriefingVisit {
  open: Partial<Record<BriefingSectionId, boolean>>;
  back?: ReturnLink;
  refused?: BriefingSectionId;
  activity?: {
    range: BriefingRange;
    filter: 'all' | 'errors' | 'work';
    kind: string;
    agent: string;
    agentName: string;
    open: string;
    offset: number;
    trail: string[];
  };
}

const visits = new WeakMap<object, Map<string, BriefingVisit>>();

/** History carries just a nonce. A fresh entry or access revision starts empty. */
export function briefingVisit(): BriefingVisit | undefined {
  const session = currentConsoleSession();
  if (
    !session?.enabled ||
    session.cache.disposed ||
    !/^\/console\/?$/.test(location.pathname)
  )
    return;
  const { cache } = session;
  let entries = visits.get(cache);
  if (!entries) {
    entries = new Map();
    visits.set(cache, entries);
    cache.onDispose(() => entries?.clear());
  }
  let id = history.state?.briefingVisit;
  if (!id) {
    id = randomUuid();
    history.replaceState({ ...history.state, briefingVisit: id }, '');
  }
  if (!entries.has(id)) {
    if (entries.size >= 20) entries.delete(entries.keys().next().value!);
    entries.set(id, { open: {} });
  }
  return entries.get(id);
}

// The refreshed audit window can move while the event stays the same.
function destination(link: HTMLAnchorElement): string {
  const url = new URL(link.href);
  if (url.pathname === '/console/audit') {
    for (const key of ['since', 'until'])
      if (url.searchParams.has(key)) url.searchParams.set(key, '');
  }
  return url.href;
}

function findLink(
  root: ShadowRoot,
  back: ReturnLink
): HTMLAnchorElement | undefined {
  let roots = [root];
  for (const host of back.hosts) {
    roots = roots.flatMap((r) =>
      [...r.querySelectorAll(host)].flatMap((el) =>
        el.shadowRoot ? [el.shadowRoot] : []
      )
    );
  }
  for (const r of roots) {
    for (const link of r.querySelectorAll<HTMLAnchorElement>('a[href]')) {
      if (
        link.closest<HTMLElement>('[data-section]')?.dataset.section ===
          back.section &&
        destination(link) === back.destination &&
        link.getClientRects().length
      )
        return link;
    }
  }
}

/** Restore only a link the current view actually offers. The shell scrolls
 * inside its slot. A slow section can leave that port too short at first. */
export function trackBriefingReturn(
  view: HTMLElement,
  page: HTMLElement,
  signal: AbortSignal
): void {
  const visit = briefingVisit();
  const port =
    view.assignedSlot?.closest<HTMLElement>('#console-main') ??
    view.closest<HTMLElement>('#console-main');
  if (!visit || !port) return;

  page.addEventListener(
    'click',
    (event) => {
      if (
        event.defaultPrevented ||
        event.button ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey ||
        event.metaKey
      )
        return;
      const path = event.composedPath();
      const link = path.find(
        (n): n is HTMLAnchorElement => n instanceof HTMLAnchorElement
      );
      if (
        !link ||
        link.target ||
        link.hasAttribute('download') ||
        link.origin !== location.origin ||
        !link.pathname.startsWith('/console/')
      )
        return;
      visit.back = {
        hosts: path
          .slice(0, path.indexOf(page))
          .filter((n): n is ShadowRoot => n instanceof ShadowRoot)
          .map((root) => root.host.localName)
          .reverse(),
        section: link.closest<HTMLElement>('[data-section]')?.dataset.section,
        destination: destination(link),
        top: port.scrollTop,
      };
    },
    { signal }
  );

  const back = visit.back;
  if (!back) return;
  delete visit.back;
  const pending = new AbortController();
  const stop = () => pending.abort();
  const restore = () => {
    if (pending.signal.aborted || signal.aborted) return;
    const link = findLink(view.shadowRoot!, back);
    if (!link) return;
    link.focus({ preventScroll: true });
    port.scrollTop = back.top;
    if (Math.abs(port.scrollTop - back.top) <= 1) stop();
  };
  const observer = new ResizeObserver(restore);
  observer.observe(page);
  page.addEventListener('briefing-updated', restore, {
    signal: pending.signal,
  });
  for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart'])
    window.addEventListener(type, stop, {
      capture: true,
      passive: true,
      signal: pending.signal,
    });
  signal.addEventListener('abort', stop, { once: true });
  pending.signal.addEventListener(
    'abort',
    () => {
      observer.disconnect();
      signal.removeEventListener('abort', stop);
    },
    { once: true }
  );
  requestAnimationFrame(restore);
}
