/**
 * The person's console frame choice and navigation reveals.
 *
 * A minimal local-storage version: the frame reads it through these four
 * exports only, so the server-backed version can replace this file without
 * touching the frame. Unset means the old frame (phase 1 default).
 */

const FRAME_KEY = 'preloop.console.frame';
const REVEALS_KEY = 'preloop.console.reveals';

/** What the navigation shows beyond its permanent entries. */
export interface ConsoleNavigation {
  /** Entry ids revealed so far (by existence, visit or pin). */
  revealed: string[];
  /** Show everything: every permitted entry, reversible. */
  showAll: boolean;
}

type Listener = () => void;
const listeners = new Set<Listener>();

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string): void {
  try {
    window.localStorage.setItem(key, value);
  } catch {
    // Storage refused (private mode, quota): the choice lasts for the page.
  }
}

let frameOverride: boolean | null = null;

function notify(): void {
  for (const listener of [...listeners]) listener();
}

/** True when this person chose the new console frame. */
export function isNewConsole(): boolean {
  if (frameOverride !== null) return frameOverride;
  return read(FRAME_KEY) === 'new';
}

/** Commit the explicit choice and tell every subscriber. */
export function setNewConsole(enabled: boolean): void {
  frameOverride = enabled;
  write(FRAME_KEY, enabled ? 'new' : 'old');
  notify();
}

/**
 * The navigation state. Phase 1 shows the full permitted tree, so
 * `showAll` defaults to true until the growth rule ships.
 */
export function getNavigation(): ConsoleNavigation {
  let revealed: string[] = [];
  try {
    const parsed: unknown = JSON.parse(read(REVEALS_KEY) ?? '[]');
    if (Array.isArray(parsed)) {
      revealed = parsed.filter((id): id is string => typeof id === 'string');
    }
  } catch {
    revealed = [];
  }
  return { revealed, showAll: true };
}

/** Remember that an entry has been revealed (a successful visit). */
export function revealEntry(id: string): void {
  const { revealed } = getNavigation();
  if (revealed.includes(id)) return;
  write(REVEALS_KEY, JSON.stringify([...revealed, id]));
  notify();
}

/** Subscribe to changes; returns the unsubscribe function. */
export function subscribeConsolePreferences(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

// Another tab's choice applies here too (on its next render).
window.addEventListener('storage', (event) => {
  if (event.key === FRAME_KEY) {
    frameOverride = null;
    notify();
  } else if (event.key === REVEALS_KEY) {
    notify();
  }
});

/** Test helper: forget the in-memory choice. */
export function resetConsolePreferencesForTest(): void {
  frameOverride = null;
  try {
    window.localStorage.removeItem(FRAME_KEY);
    window.localStorage.removeItem(REVEALS_KEY);
  } catch {
    // Nothing stored.
  }
  notify();
}
