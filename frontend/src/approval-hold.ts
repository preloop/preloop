import { currentConsoleSession } from './console-session';

/**
 * Undo for an approval, by not sending it yet.
 *
 * The console keeps the approval for a few seconds and then sends it. Until
 * then the server knows nothing of it: the request still waits, nothing has
 * run, and Undo has nothing to take back. Somebody else's decision, a deadline
 * or a closed browser can only leave the call not approved.
 *
 * Only approvals given in the console wait. A phone, a notification, a chat
 * button, the CLI, a rule or a timeout never comes through here.
 */

const UNDO_MS = 5000;
/** With less time than this left after the wait, an approval goes at once. */
const SPARE_MS = 15_000;

let undoMs = UNDO_MS;

interface Hold {
  ids: Set<string>;
  approve: boolean;
  /** When the approval is sent, on the clock of `performance.now()`. */
  until: number;
  release: () => void;
}

const holds = new Set<Hold>();
const changed = new EventTarget();
const tell = (): void => void changed.dispatchEvent(new Event('change'));

/** Whether an approval of this row waits to be sent. */
export function isHeld(id: string | undefined): boolean {
  return id !== undefined && [...holds].some((hold) => hold.ids.has(id));
}

/** When a held approval is sent, on the clock of `performance.now()`. */
export function heldUntil(id: string | undefined): number | undefined {
  if (id === undefined) return undefined;
  return [...holds].find((hold) => hold.ids.has(id))?.until;
}

/** What a held decision will do. Undefined when nothing is held. */
export function heldChoice(id: string | undefined): boolean | undefined {
  if (id === undefined) return undefined;
  return [...holds].find((hold) => hold.ids.has(id))?.approve;
}

/** Take approvals back that were not sent yet. */
export function undoHeld(...ids: string[]): void {
  for (const hold of [...holds]) {
    for (const id of ids) hold.ids.delete(id);
    if (!hold.ids.size) hold.release();
  }
  tell();
}

export function onHeld(listener: () => void): () => void {
  changed.addEventListener('change', listener);
  return () => changed.removeEventListener('change', listener);
}

/** Send what waits now. A page that goes away may get no later chance. */
export function releaseHeld(): void {
  for (const hold of [...holds]) hold.release();
}

function onHidden(): void {
  if (document.visibilityState === 'hidden') releaseHeld();
}

/**
 * Wait until the person can no longer undo.
 *
 * @param ids The rows approved with one press.
 * @param deadline The earliest deadline among them.
 * @param approve What the press was. Extensions and mixed lists hold a denial.
 * @returns The rows still to approve: none after Undo or a sign-out.
 */
export async function holdApproval(
  ids: readonly string[],
  deadline: string | null = null,
  approve = true
): Promise<Set<string>> {
  const left = deadline ? Date.parse(deadline) - Date.now() : Infinity;
  if (!undoMs || left < undoMs + SPARE_MS) return new Set(ids);
  const cache = currentConsoleSession()?.cache;
  const hold: Hold = {
    ids: new Set(ids),
    approve,
    until: performance.now() + undoMs,
    release: () => {},
  };
  if (!holds.size) {
    window.addEventListener('pagehide', releaseHeld);
    document.addEventListener('visibilitychange', onHidden);
  }
  await new Promise<void>((resolve) => {
    const timer = window.setTimeout(resolve, undoMs);
    hold.release = () => {
      window.clearTimeout(timer);
      resolve();
    };
    holds.add(hold);
    tell();
  });
  holds.delete(hold);
  if (!holds.size) {
    window.removeEventListener('pagehide', releaseHeld);
    document.removeEventListener('visibilitychange', onHidden);
  }
  tell();
  return cache === currentConsoleSession()?.cache && !cache?.disposed
    ? hold.ids
    : new Set();
}

/** Test seam: how long Undo is offered. Without a value, as in the product. */
export function setUndoWindowForTest(ms = UNDO_MS): void {
  releaseHeld();
  undoMs = ms;
}
