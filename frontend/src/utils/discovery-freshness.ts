/**
 * Copy for how fresh and how complete extension discovery is: the runner's
 * schedule (last successful scan, next attempt, what it covered), a
 * finding's age, and the confidence of a device's latest report.
 */
import { formatFutureRelativeTime, formatRelativeTime } from './date';

export type DiscoveryKind =
  'plugin' | 'skill' | 'hook' | 'command' | 'mcp_server';

export interface RunnerDiscoveryCoverage {
  profiles: 'current' | 'all_users';
  project_roots: number;
  partial_kinds: DiscoveryKind[];
}

/** The heartbeat's `discovery_status` capability. */
export interface RunnerDiscoveryStatus {
  result: string;
  last_success?: string;
  next_attempt?: string;
  interval_seconds?: number;
  trigger?: 'startup' | 'schedule' | 'change' | 'session_start';
  coverage?: RunnerDiscoveryCoverage;
}

const KIND_PLURAL: Record<DiscoveryKind, string> = {
  plugin: 'plugins',
  skill: 'skills',
  hook: 'hooks',
  command: 'commands',
  mcp_server: 'MCP servers',
};

const TRIGGER: Record<NonNullable<RunnerDiscoveryStatus['trigger']>, string> = {
  startup: 'at runner start',
  schedule: 'on schedule',
  change: 'after a change',
  session_start: 'at a session start',
};

/** Kinds as plural nouns, in the order given: "skills, MCP servers". */
export function kindList(kinds: readonly string[]): string {
  return kinds
    .map((kind) => KIND_PLURAL[kind as DiscoveryKind] ?? kind)
    .join(', ');
}

/** "Last scan 3m ago, after a change · next in 23h". */
export function discoveryScheduleText(
  status: RunnerDiscoveryStatus,
  now: Date = new Date()
): string {
  if (status.result === 'disabled on device')
    return 'Discovery off on this device';
  if (status.result === 'disabled by account policy')
    return 'Discovery off in account settings';
  const parts = [
    status.last_success
      ? `Last scan ${formatRelativeTime(status.last_success, now)}` +
        (status.trigger ? `, ${TRIGGER[status.trigger]}` : '')
      : 'No successful scan yet',
  ];
  if (status.next_attempt) {
    const next = formatFutureRelativeTime(status.next_attempt, now);
    parts.push(next === 'expired' ? 'next attempt due' : `next ${next}`);
  }
  return parts.join(' · ');
}

/** "Scanned: runner user, 2 project roots · incomplete: skills". */
export function discoveryCoverageText(
  coverage: RunnerDiscoveryCoverage
): string {
  const profiles =
    coverage.profiles === 'all_users' ? 'all user profiles' : 'runner user';
  const roots =
    coverage.project_roots === 0
      ? 'no project roots'
      : `${coverage.project_roots} project root${coverage.project_roots === 1 ? '' : 's'}`;
  const text = `Scanned: ${profiles}, ${roots}`;
  return coverage.partial_kinds.length
    ? `${text} · incomplete: ${kindList(coverage.partial_kinds)}`
    : text;
}

/** "Open for 3h": how long a finding has been open. */
export function findingAgeText(
  openedAt: string,
  now: Date = new Date()
): string {
  const age = formatRelativeTime(openedAt, now, { withSuffix: false });
  return age === 'just now' ? 'Open for under a minute' : `Open for ${age}`;
}

/** Confidence of a device's latest report, from the inventory coverage row. */
export function reportCoverageText(coverage: {
  completeness: 'complete' | 'partial' | 'unknown';
  partial_kinds?: string[] | null;
  reasons: string[];
}): string {
  if (coverage.completeness === 'complete') return 'Complete';
  if (coverage.completeness === 'unknown')
    return 'Unknown: the collector predates coverage reporting';
  // null: the collector made no per-kind claims, so a partial report
  // removes nothing. []: every kind was listed and removals counted.
  if (coverage.partial_kinds == null)
    return 'Partial: the report did not list every kind, so nothing absent from it counts as removed.';
  if (coverage.partial_kinds.length)
    return (
      `Partial: ${kindList(coverage.partial_kinds)} not fully listed. ` +
      'Other kinds are complete, so their removals count.'
    );
  return 'Partial for another reason. Every extension kind was fully listed, so removals count.';
}

/**
 * The same facts in short lines for a table cell: "Scanned 2m ago",
 * "Next in 22h", "1 project root", "Skills partial".
 */
export function discoveryRowLines(
  status: RunnerDiscoveryStatus,
  now: Date = new Date()
): string[] {
  if (
    status.result === 'disabled on device' ||
    status.result === 'disabled by account policy'
  )
    return ['Discovery off'];
  const lines = [
    status.last_success
      ? `Discovery scan ${formatRelativeTime(status.last_success, now)}`
      : 'No discovery scan yet',
  ];
  if (status.next_attempt) {
    const next = formatFutureRelativeTime(status.next_attempt, now);
    lines.push(next === 'expired' ? 'Next due' : `Next ${next}`);
  }
  const coverage = status.coverage;
  if (coverage) {
    if (coverage.profiles === 'all_users') lines.push('All profiles');
    lines.push(
      coverage.project_roots === 0
        ? 'No project roots'
        : `${coverage.project_roots} project root${coverage.project_roots === 1 ? '' : 's'}`
    );
    if (coverage.partial_kinds.length) {
      const kinds = kindList(coverage.partial_kinds);
      lines.push(`${kinds[0].toUpperCase()}${kinds.slice(1)} partial`);
    }
  }
  return lines;
}
