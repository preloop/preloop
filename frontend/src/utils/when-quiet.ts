/** How long the shell leaves the network to the page that was opened. */
export const quiet = { ms: 2_500 };

/**
 * Run a shell read that nothing on screen waits for, after the page has had
 * time to ask for its own. A hidden tab waits until somebody looks at it.
 *
 * @returns A function that cancels the read if it has not started.
 */
export function whenQuiet(read: () => void, delay = quiet.ms): () => void {
  let done = false;
  const run = (): void => {
    if (done || document.hidden) return;
    cancel();
    read();
  };
  const cancel = (): void => {
    done = true;
    window.clearTimeout(timer);
    document.removeEventListener('visibilitychange', run);
  };
  const timer = window.setTimeout(() => {
    document.addEventListener('visibilitychange', run);
    run();
  }, delay);
  return cancel;
}
