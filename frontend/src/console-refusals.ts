import type { ConsoleReadCache } from './console-read-cache';
import { currentConsoleSession } from './console-session';

/** A decision this person sent and the server did not take. */
export interface RefusedDecision {
  /** The Inbox row it was about. */
  id: string;
  /** Which call or question, so two of them can be told apart. */
  about: string;
  /** What happened instead, and that the person's own answer did not count. */
  text: string;
  /** The case, with the whole record. */
  href: string;
}

const changed = new EventTarget();
let kept: Array<
  RefusedDecision & { readonly cache: ConsoleReadCache | undefined }
> = [];

/**
 * Refused decisions this person has not put away yet, oldest first. They
 * outlive the row and the page they came from, but never the signed-in
 * person or account.
 */
export function refusedDecisions(): RefusedDecision[] {
  const cache = currentConsoleSession()?.cache;
  kept = kept.filter((item) => item.cache === cache && !cache?.disposed);
  return kept;
}

/** Keep a refusal until it is put away. A later text for a row replaces it. */
export function keepRefusal(refusal: RefusedDecision): void {
  const cache = currentConsoleSession()?.cache;
  const at = kept.findIndex((item) => item.id === refusal.id);
  if (at < 0) kept = [...kept, { ...refusal, cache }];
  else kept = kept.map((item, i) => (i === at ? { ...refusal, cache } : item));
  changed.dispatchEvent(new Event('change'));
}

/** The person has read it. */
export function putAwayRefusal(id: string): void {
  kept = kept.filter((item) => item.id !== id);
  changed.dispatchEvent(new Event('change'));
}

export function onRefusals(listener: () => void): () => void {
  changed.addEventListener('change', listener);
  return () => changed.removeEventListener('change', listener);
}
