/** The longest a shell read waits for the page, however long the page reads. */
export const AFTER_PAGE_CAP_MS = 2_000;
/** No request under way for this long: the page has what it asked for. */
export const AFTER_PAGE_LULL_MS = 150;

let underWay = 0;
const waiting = new Set<() => void>();

/** Count one request to the server. Call the result once it is answered. */
export function requestStarted(): () => void {
  underWay++;
  let open = true;
  return () => {
    if (!open) return;
    open = false;
    if (--underWay === 0) for (const check of [...waiting]) check();
  };
}

/**
 * Run a read of the console frame after the reads of the page that is opening,
 * so it does not compete with them. A slow, failed or endless page read holds
 * it back no longer than `cap`.
 *
 * @returns A function that cancels the read if it has not started.
 */
export function afterPageReads(
  read: () => void,
  cap = AFTER_PAGE_CAP_MS
): () => void {
  let lull: number | undefined;
  const cancel = (): void => {
    window.clearTimeout(lull);
    window.clearTimeout(limit);
    waiting.delete(check);
  };
  const run = (): void => {
    cancel();
    read();
  };
  const check = (): void => {
    window.clearTimeout(lull);
    lull = window.setTimeout(() => {
      // Another read began in the meantime. Its end checks again.
      if (!underWay) run();
    }, AFTER_PAGE_LULL_MS);
  };
  const limit = window.setTimeout(run, cap);
  waiting.add(check);
  if (!underWay) check();
  return cancel;
}
