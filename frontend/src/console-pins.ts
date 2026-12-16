/**
 * Personal pinned views: shortcuts to a filtered list, saved per person,
 * account and scope. A pin keeps the destination, tab, structured filters and
 * relative range. It never keeps search text, selected rows, cursors or
 * results, so opening a pin always reads fresh.
 *
 * Pins live in this browser until the server keeps them with the person's
 * console preferences; the store's shape matches that descriptor so the
 * storage can move without changing callers.
 */
import {
  INBOX_KINDS,
  INBOX_STATUSES,
  inboxHref,
  type InboxFilters,
} from './console-inbox-item';
import type { ConsoleScope } from './console-read-cache';
import { currentConsoleSession } from './console-session';

/** Fired on window whenever this person's pins change. */
export const PINS_CHANGED_EVENT = 'preloop-pins-changed';
/** A person keeps at most this many pins; the oldest drop first. */
export const PIN_LIMIT = 20;

/** The lists that offer Pin view today. */
export type PinnedList = 'inbox';

export interface PinnedView {
  /** Stable identity of the list and its filters: equal filters, equal id. */
  id: string;
  list: PinnedList;
  name: string;
  href: string;
  filters: Omit<InboxFilters, 'q'>;
}

const STATES = new Set(['waiting', 'decided']);
const RANGES = new Set(['24h', '7d', '30d', '1y']);
const KINDS = new Set<string>(INBOX_KINDS.map(([kind]) => kind));

function storageKey(scope: ConsoleScope): string {
  return [
    'preloop.console.pins',
    scope.effectivePerson,
    scope.account,
    scope.scope,
  ].join(':');
}

function currentKey(): string | null {
  const scope = currentConsoleSession()?.cache.scope;
  return scope ? storageKey(scope) : null;
}

/** Structured filters only; search text is never part of a pin. */
function cleanFilters(
  filters: Partial<InboxFilters>
): Omit<InboxFilters, 'q'> | null {
  const state = filters.state ?? 'waiting';
  const range = filters.range ?? '30d';
  const kind = filters.kind ?? null;
  if (!STATES.has(state) || !RANGES.has(range)) return null;
  if (kind !== null && !KINDS.has(kind)) return null;
  const { status, tool } = filters;
  if (
    status !== undefined &&
    !INBOX_STATUSES.some(([value]) => status === value)
  )
    return null;
  if (
    tool !== undefined &&
    (typeof tool !== 'string' || !tool || tool.length > 255)
  )
    return null;
  return {
    state,
    kind,
    range,
    ...(state === 'decided' && status && { status }),
    ...(state === 'decided' && tool && { tool }),
  };
}

/** The identity of a filtered list, so equivalent selections deduplicate. */
export function pinId(
  list: PinnedList,
  filters: Partial<InboxFilters>
): string {
  const clean = cleanFilters(filters);
  if (!clean) return '';
  const parts = [list, clean.state, clean.kind ?? 'all', clean.range];
  if (clean.status || clean.tool)
    parts.push(clean.status ?? '', encodeURIComponent(clean.tool ?? ''));
  return parts.join(':');
}

/** Validate a stored descriptor; anything unknown is dropped, never widened. */
function valid(raw: unknown): PinnedView | null {
  if (!raw || typeof raw !== 'object') return null;
  const value = raw as Partial<PinnedView>;
  if (value.list !== 'inbox' || typeof value.name !== 'string') return null;
  const filters = cleanFilters(value.filters ?? {});
  if (!filters) return null;
  return {
    id: pinId('inbox', filters),
    list: 'inbox',
    name: value.name.slice(0, 120),
    href: inboxHref(filters),
    filters,
  };
}

/** This person's pins in the current account and scope, oldest first. */
export function readPins(): PinnedView[] {
  const key = currentKey();
  if (!key) return [];
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(key) ?? '[]');
    if (!Array.isArray(parsed)) return [];
    const seen = new Set<string>();
    return parsed.map(valid).filter((pin): pin is PinnedView => {
      if (!pin || seen.has(pin.id)) return false;
      seen.add(pin.id);
      return true;
    });
  } catch {
    return [];
  }
}

function write(pins: PinnedView[]): void {
  const key = currentKey();
  if (!key) return;
  try {
    localStorage.setItem(key, JSON.stringify(pins.slice(-PIN_LIMIT)));
  } catch {
    // Storage full or blocked: the pin simply is not kept.
  }
  window.dispatchEvent(new Event(PINS_CHANGED_EVENT));
}

/** Whether this filtered list is already pinned. */
export function isPinned(
  list: PinnedList,
  filters: Partial<InboxFilters>
): boolean {
  const id = pinId(list, filters);
  return !!id && readPins().some((pin) => pin.id === id);
}

/** Pin a filtered list. Pinning equivalent filters again keeps one pin. */
export function pinView(view: {
  list: PinnedList;
  name: string;
  filters: Partial<InboxFilters>;
}): PinnedView | null {
  const pin = valid({ ...view, filters: { ...view.filters, q: '' } });
  if (!pin || !currentKey()) return null;
  const pins = readPins().filter((p) => p.id !== pin.id);
  write([...pins, pin]);
  return pin;
}

/** Remove only this shortcut. */
export function unpinView(id: string): void {
  write(readPins().filter((pin) => pin.id !== id));
}

/** "Waiting · Approvals · 7d": the filters a pin restores. */
export function pinSummary(pin: PinnedView): string {
  const parts = [pin.filters.state === 'decided' ? 'Decided' : 'Waiting'];
  const kind = INBOX_KINDS.find(([key]) => key === pin.filters.kind)?.[1];
  parts.push(
    pin.filters.kind === 'failures' ? 'Failures' : (kind ?? 'All kinds')
  );
  const status = INBOX_STATUSES.find(
    ([key]) => key === pin.filters.status
  )?.[1];
  if (status) parts.push(status);
  if (pin.filters.tool) parts.push(pin.filters.tool);
  parts.push(pin.filters.range);
  return parts.join(' · ');
}
