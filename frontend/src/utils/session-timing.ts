/** Local User Timing entries for DevTools. Never include queries, URLs or IDs. */
export function measureSession(
  phase: 'find' | 'first-row' | 'reader' | 'back',
  start: number,
  detail: {
    scope: 'agent' | 'account' | 'scoped';
    status?: number;
    count?: number;
  }
): void {
  try {
    const name = 'preloop.sessions.' + phase;
    // Bound the timing buffer in long-lived views. PerformanceObservers still
    // receive each sample.
    performance.clearMeasures(name);
    performance.measure(name, { start, detail });
  } catch {
    // Timing support must never prevent browsing.
  }
}
