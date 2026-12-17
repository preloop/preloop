/**
 * The handoff from Find, Start and other launchers to the Preloop agent
 * panel. It is a small module on purpose: launchers import it without
 * loading the panel bundle, and an Ask made before the lazily loaded panel
 * has mounted waits here until the panel takes it. Nothing here sends.
 */

/** Open the panel from anywhere, with an editable draft. Never sends. */
export const ASK_EVENT = 'preloop-agent-ask';

/** How long an Ask waits for the panel to mount before it is dropped. */
export const PENDING_ASK_MS = 15_000;

export interface AskDetail {
  text?: string;
  source?: 'typed' | 'voice';
  /**
   * Start a new conversation for these words. The current thread is left
   * alone (it stays under Sessions); the words never join it.
   */
  fresh?: boolean;
  /** Account and identity the words were typed in. */
  scope?: string;
}

let pending: { detail: AskDetail; at: number } | null = null;

export function askPreloopAgent(detail: AskDetail = {}): void {
  pending = { detail, at: Date.now() };
  window.dispatchEvent(new CustomEvent<AskDetail>(ASK_EVENT, { detail }));
}

/**
 * The Ask waiting for a panel, if it is recent and was made in this scope.
 * Taking it clears it, so one Ask opens the panel once.
 */
export function takePendingAsk(scope: string): AskDetail | null {
  const waiting = pending;
  pending = null;
  if (!waiting || Date.now() - waiting.at > PENDING_ASK_MS) return null;
  const from = waiting.detail.scope;
  if (from !== undefined && from !== scope) return null;
  return waiting.detail;
}

/** Drop a waiting Ask, for example when the account changes. */
export function clearPendingAsk(): void {
  pending = null;
}

/** Window event: open Find with these words (cancelled when Find handled it). */
export const FIND_EVENT = 'preloop-find';

/** Ask Find to search these words. False when no Find is mounted. */
export function findWords(query: string): boolean {
  return !window.dispatchEvent(
    new CustomEvent(FIND_EVENT, { detail: { query }, cancelable: true })
  );
}
