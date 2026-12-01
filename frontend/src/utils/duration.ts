/**
 * Compact elapsed-time format shared by the transcript footer and the live
 * status line: `Ns`, then `Nm SSs`, then `Nh MMm SSs`.
 *
 * Format from openai/codex codex-rs/tui `fmt_elapsed_compact` (Apache-2.0).
 */
export function formatElapsedCompact(ms: number): string {
  const total = Math.max(0, Math.floor((Number.isFinite(ms) ? ms : 0) / 1000));
  if (total < 60) return `${total}s`;
  const pad = (value: number): string => String(value).padStart(2, '0');
  if (total < 3600) return `${Math.floor(total / 60)}m ${pad(total % 60)}s`;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  return `${hours}h ${pad(minutes)}m ${pad(total % 60)}s`;
}

/**
 * A call or wait duration in words a person reads at a glance: `420 ms`
 * under a second, `2.3s` under ten seconds, then `1m 42s` and `1h 5m`.
 * The audit timeline used to print raw milliseconds (`102254ms`).
 */
export function formatCallDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  if (seconds < 10) return `${seconds.toFixed(1)}s`;
  const total = Math.round(seconds);
  if (total < 60) return `${total}s`;
  if (total < 3600) {
    const rest = total % 60;
    return rest ? `${Math.floor(total / 60)}m ${rest}s` : `${total / 60}m`;
  }
  // Round to whole minutes first, so 1h 59m 30s reads 2h, not 1h 60m.
  const totalMinutes = Math.round(total / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
}
