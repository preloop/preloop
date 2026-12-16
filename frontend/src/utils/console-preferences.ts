/**
 * The person's console frame choice and navigation reveals.
 *
 * A minimal local-storage version: the frame reads it through these
 * exports only, so the server-backed version can replace this file without
 * touching the frame. Unset means the old frame (phase 1 default).
 */

const FRAME_KEY = 'preloop.console.frame';
const SHOW_ALL_KEY = 'preloop.console.show-everything';
const REVEALS_KEY = 'preloop.console.reveals';

/** Local profile gates stand in for the scoped navigation read. */
export interface ConsoleNavigation {
  scope: string;
  children: Record<string, string[]>;
  exists: Record<string, boolean>;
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

/** Read the local choice until the authorized projection is available. */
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
  return {
    scope: 'local',
    // The local stand-in leaves access checks to the profile gates.
    children: {
      home: ['briefing'],
      inbox: ['attention'],
      agents: ['agents'],
      people: ['members', 'teams', 'invitations', 'grants'],
      devices: ['devices'],
      tools: ['tools'],
      models: ['models'],
      rules: ['rules'],
      flows: ['flows', 'runners', 'trackers'],
      runs: ['runs'],
      sessions: ['sessions'],
      audit: ['events', 'records', 'artifacts'],
      spend: ['spend'],
      reports: ['delivery', 'weekly', 'compliance'],
      settings: ['account', 'personal'],
      invite: ['invite'],
      emergency: ['emergency'],
    },
    exists: {},
    revealed,
    showAll: read(SHOW_ALL_KEY) === 'true',
  };
}

export async function loadNavigation(): Promise<ConsoleNavigation> {
  return getNavigation();
}

export function getConsolePreferences(): {
  scope: string;
  revealed: string[];
  show_everything: boolean;
} {
  const { scope, revealed, showAll } = getNavigation();
  return { scope, revealed, show_everything: showAll };
}

export async function setShowEverything(on: boolean): Promise<void> {
  write(SHOW_ALL_KEY, String(on));
  if (getNavigation().showAll !== on) throw new Error('Sidebar unavailable.');
  notify();
}

export async function revealEntries(ids: readonly string[]): Promise<void> {
  const { revealed } = getNavigation();
  const next = new Set([...revealed, ...ids]);
  if (next.size === revealed.length) return;
  write(REVEALS_KEY, JSON.stringify([...next]));
  const saved = getNavigation();
  if (!ids.every((id) => saved.revealed.includes(id)))
    throw new Error('Sidebar unavailable.');
  notify();
}

export async function revealEntry(id: string): Promise<boolean> {
  try {
    await revealEntries([id]);
    return true;
  } catch {
    return false;
  }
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
  } else if (event.key === REVEALS_KEY || event.key === SHOW_ALL_KEY) {
    notify();
  }
});

/** Test helper: forget the in-memory choice. */
export function resetConsolePreferencesForTest(): void {
  frameOverride = null;
  try {
    window.localStorage.removeItem(FRAME_KEY);
    window.localStorage.removeItem(REVEALS_KEY);
    window.localStorage.removeItem(SHOW_ALL_KEY);
  } catch {
    // Nothing stored.
  }
  notify();
}
