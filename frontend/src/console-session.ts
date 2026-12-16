/**
 * The authenticated frame's current list session: the person's frame choice,
 * permissions and the one read cache of the resolved scope. The console shell
 * owns it; routed leaves read it before they connect (never from a URL).
 */
import type { ConsoleReadCache } from './console-read-cache';

export interface ConsoleSession {
  /** The person chose the new frame and both frames are available. */
  enabled: boolean;
  permissions: string[] | null;
  cache: ConsoleReadCache;
}

let current: ConsoleSession | null = null;

/** The live session, or null before identity resolves or after sign-out. */
export function currentConsoleSession(): ConsoleSession | null {
  return current && !current.cache.disposed ? current : null;
}

/** Called by the shell only. Disposes the previous cache when it changes. */
export function setConsoleSession(next: ConsoleSession | null): void {
  if (current && current.cache !== next?.cache) current.cache.dispose();
  current = next;
}

let traversing = false;

/** The shell marks a Back or Forward visit so a list can restore its place. */
export function markHistoryTraversal(on: boolean): void {
  traversing = on;
}

/** Whether the navigation now mounting came from Back or Forward. */
export function isHistoryTraversal(): boolean {
  return traversing;
}
