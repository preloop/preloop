/**
 * The handoff from Find, Start and other launchers to the Preloop agent
 * panel. It is a small module on purpose: launchers import it without
 * loading the panel bundle, and an Ask made before the lazily loaded panel
 * has mounted waits here until the panel takes it. Only an Ask that says
 * `send`, made by a person pressing Send, is sent by the panel.
 */

import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';

export type AgentStatus = 'idle' | 'working' | 'unread' | 'decision';

/** Open the panel from anywhere, with an editable draft unless it says send. */
export const ASK_EVENT = 'preloop-agent-ask';

/** How long an Ask waits for the panel to mount before it is dropped. */
export const PENDING_ASK_MS = 15_000;

export interface AskDetail {
  text?: string;
  trigger?: HTMLElement;
  dialog?: SlDialog;
  source?: 'typed' | 'voice';
  /**
   * Start a new conversation for these words. The current thread is left
   * alone (it stays under Sessions); the words never join it.
   */
  fresh?: boolean;
  /** Account and identity the words were typed in. */
  scope?: string;
  /** The person already pressed Send on these words. Needs `fresh`. */
  send?: boolean;
  /** Whether the session these words were typed in is still the current one. */
  current?: () => boolean;
  /** Told once whether the server accepted the words of a `send`. */
  settled?: (sent: boolean) => void;
}

/** Window event: the person is about to write to the agent somewhere else. */
export const PREPARE_EVENT = 'preloop-agent-prepare';

/**
 * Tell a mounted panel that the person started writing a first message, so
 * its workspace can start meanwhile. Sends no words and opens nothing.
 */
export function prepareAgent(): void {
  window.dispatchEvent(new CustomEvent(PREPARE_EVENT));
}

/**
 * How many Asks may wait for the panel to mount. Asks made in quick
 * succession (or in the same tick) before the panel loads all reach it in
 * order, so none silently replaces another; beyond this the oldest wait
 * longest and the newest is refused rather than overwriting it.
 */
export const PENDING_ASK_LIMIT = 6;

let pending: Array<{ detail: AskDetail; at: number }> = [];

export function askPreloopAgent(detail: AskDetail = {}): void {
  const now = Date.now();
  pending = pending.filter((p) => now - p.at <= PENDING_ASK_MS);
  if (pending.length < PENDING_ASK_LIMIT) pending.push({ detail, at: now });
  window.dispatchEvent(new CustomEvent<AskDetail>(ASK_EVENT, { detail }));
}

/**
 * Every recent Ask waiting for a panel in this scope, oldest first. Taking
 * them clears the queue, so one Ask opens the panel once.
 */
export function takePendingAsks(scope: string): AskDetail[] {
  const waiting = pending;
  pending = [];
  const now = Date.now();
  return waiting
    .filter((p) => now - p.at <= PENDING_ASK_MS)
    .filter((p) => p.detail.scope === undefined || p.detail.scope === scope)
    .map((p) => p.detail);
}

/** The latest waiting Ask in this scope (the queue is cleared). */
export function takePendingAsk(scope: string): AskDetail | null {
  const waiting = takePendingAsks(scope);
  return waiting[waiting.length - 1] ?? null;
}

/** Drop every waiting Ask, for example when the account changes. */
export function clearPendingAsk(): void {
  pending = [];
}

/** Window event: open Find with these words (cancelled when Find handled it). */
export const FIND_EVENT = 'preloop-find';

/** Ask Find to search these words. False when no Find is mounted. */
export function findWords(query: string): boolean {
  return !window.dispatchEvent(
    new CustomEvent(FIND_EVENT, { detail: { query }, cancelable: true })
  );
}
