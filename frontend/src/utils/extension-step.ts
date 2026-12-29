/**
 * What a waiting extension is, when it changed and what the next step on it
 * can be. The Inbox row, its group and the confirmation read the same facts.
 */
import type { InboxRow } from '../console-inbox-item';
import type { Selection } from '../components/extension-evidence';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import { agentKindLabel } from './agent-kinds';
import type { RiskCheck } from './extension-risk';
import { formatLocalDateTime, formatRelativeTime } from './date';

/** How much of a version the console can show. */
export interface VersionText {
  state: 'full' | 'partial' | 'none';
  stored: number;
  entries: number;
  withheld: number;
  reason: string | null;
}

export interface AlikeGroup {
  key: string;
  kind: 'marketplace' | 'plugin' | 'publisher' | 'content' | 'own';
  label: string | null;
  count?: number;
}

/** One discovery, as the routed read describes it. */
export interface DiscoveryEvidence {
  agent_kind: string;
  extension_kind: string;
  extension_id?: string;
  name?: string;
  description?: string | null;
  versions?: string[];
  sources?: string[];
  devices: number;
  fingerprint?: string;
  reason?: string;
  content_hash?: string | null;
  missing_hash?: boolean;
  evidence_only?: boolean;
  review_id?: string;
  device_refs?: string[];
  people?: number;
  approval_state?: string;
  effective_state?: string;
  pin_count?: number;
  content_hashes?: Array<{ content_hash?: string | null; count?: number }>;
  capabilities?: unknown[];
  last_seen_at?: string | null;
  change?: 'new' | 'changed' | 'unreadable';
  changed_at?: string | null;
  decided_at?: string | null;
  first_seen_at?: string | null;
  decision_revision?: number;
  open_versions?: number;
  baseline_hash?: string | null;
  baseline_text?: boolean;
  text?: VersionText;
  check?: RiskCheck;
  group?: AlikeGroup;
}

const NOUNS: Record<string, string> = {
  skill: 'skill',
  command: 'command',
  subagent: 'subagent',
  plugin: 'plugin',
  mcp_server: 'MCP server',
  hook: 'hook',
  agent: 'agent type',
};
const DECIDABLE = new Set([
  'skill',
  'plugin',
  'command',
  'hook',
  'subagent',
  'mcp_server',
]);

export const evidenceOf = (row: InboxRow): DiscoveryEvidence =>
  row.evidence as unknown as DiscoveryEvidence;

export const nounOf = (kind: string): string => NOUNS[kind] ?? kind;

export function nameOf(row: InboxRow): string {
  const e = evidenceOf(row);
  return e.name || e.extension_id || agentKindLabel(e.agent_kind);
}

/**
 * The next step a row can offer:
 *
 * - `decide`: one exact version, all of it readable here. Also with others.
 * - `confirm`: one exact version, partly or not readable. Alone, after a
 *   question that says what could not be read.
 * - `review`: no single version to approve, so its own page decides.
 */
export type ExtensionStep = 'decide' | 'confirm' | 'review';

export function stepOf(row: InboxRow): ExtensionStep {
  const e = evidenceOf(row);
  if (
    !extensionSelection(row) ||
    e.missing_hash ||
    e.change === 'unreadable' ||
    !e.content_hash ||
    e.open_versions !== 1 ||
    e.decision_revision === undefined ||
    !e.text
  )
    return 'review';
  return e.text.state === 'full' ? 'decide' : 'confirm';
}

/** Whether this person may decide extensions at all. */
export function mayDecideExtensions(): boolean {
  const session = currentConsoleSession();
  return (
    !!session?.enabled &&
    hasPermission(session.permissions, 'manage_agents') &&
    hasPermission(session.permissions, 'view_agents')
  );
}

/** Freeze the exact natural key, revision and routed evidence. */
export function extensionSelection(row: InboxRow): Selection | undefined {
  const e = evidenceOf(row);
  if (
    row.kind !== 'discoveries' ||
    !row.eligible ||
    row.state !== 'waiting' ||
    e.evidence_only ||
    !e.agent_kind ||
    !e.extension_id ||
    !DECIDABLE.has(e.extension_kind)
  )
    return;
  return {
    agent_kind: e.agent_kind,
    extension_kind: e.extension_kind as Selection['extension_kind'],
    extension_id: e.extension_id,
    revision: e.decision_revision,
    review_id: e.review_id,
    content_hash: e.content_hash ?? undefined,
  };
}

/** Why the row needs its own page, in one sentence. Empty when it does not. */
export function reviewReason(row: InboxRow): string {
  const e = evidenceOf(row);
  if (stepOf(row) !== 'review') return '';
  if (e.evidence_only)
    return 'The device did not name it. Ask for a named report before deciding.';
  if ((e.open_versions ?? 0) > 1)
    return `${e.open_versions} different versions are in use. Choose which of them to approve.`;
  if (!e.missing_hash && e.change !== 'unreadable') return '';
  return e.extension_kind === 'mcp_server'
    ? 'The device sent nothing that identifies this version.'
    : 'A device could not read its content, so there is no exact version to approve. Ask for a fresh report.';
}

/** What cannot be read here, in one sentence. Empty when all of it can. */
export function unreadPart(row: InboxRow): string {
  const { text, extension_kind: kind } = evidenceOf(row);
  if (!text || text.state === 'full') return '';
  if (text.state === 'none')
    return kind === 'mcp_server'
      ? 'An MCP server has no text to read. Only its configuration is approved, not what the server does.'
      : text.reason === 'excluded'
        ? 'The device was told not to send its text, so nothing can be read here.'
        : 'No text was sent for this version, so nothing can be read here.';
  const withheld = text.withheld
    ? `${text.withheld} of ${text.entries} ${kind === 'hook' ? 'commands' : 'files'} cannot be read here. `
    : '';
  return (
    withheld +
    (text.reason === 'redacted' || !text.withheld
      ? 'The device removed secrets from the text, so it could not be checked against the version.'
      : 'Their content is part of the version you approve.')
  );
}

const dayFormat = new Intl.DateTimeFormat(undefined, {
  day: 'numeric',
  month: 'short',
});

/** When it happened: short for the row, whole for its tooltip. */
export function happened(row: InboxRow): {
  at: string;
  text: string;
  title: string;
} {
  const e = evidenceOf(row);
  if (e.change === 'changed' && !e.changed_at) {
    const at = e.decided_at ?? row.requested_at ?? '';
    return {
      at,
      text: at ? `after ${dayFormat.format(new Date(at))}` : 'date unknown',
      title: at
        ? `The exact date was not recorded. It changed after the last decision on ${formatLocalDateTime(at)}.`
        : 'The date was not recorded.',
    };
  }
  const at =
    (e.change === 'changed'
      ? e.changed_at
      : e.change === 'new'
        ? e.first_seen_at
        : null) ??
    row.requested_at ??
    '';
  return {
    at,
    text: at ? formatRelativeTime(at) : '',
    title: at
      ? `${e.change === 'changed' ? 'Changed' : 'First seen'} ${formatLocalDateTime(at)}`
      : '',
  };
}

/** What alike items have in common. */
export function groupTitle(group: AlikeGroup): string {
  switch (group.kind) {
    case 'marketplace':
      return `From ${group.label}`;
    case 'plugin':
      return `Part of ${group.label}`;
    case 'publisher':
      // The extension writes this about itself.
      return `Names ${group.label} as its publisher`;
    default:
      return 'The same content';
  }
}
