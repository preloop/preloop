import type { InboxRow } from '../console-inbox-item';
import type { ExtensionContent } from '../extension-content-api';
import type { RiskOverview } from '../extension-risk-api';
import type { RiskCheck } from '../utils/extension-risk';
import type { DiscoveryEvidence } from '../utils/extension-step';

export const hashOf = (n: number): string =>
  `sha256:${String(n % 10).repeat(64)}`;

/** One new or changed extension as the routed read serves it. */
export function extensionRow(
  n: number,
  evidence: Partial<DiscoveryEvidence> = {},
  extra: Partial<InboxRow> = {}
): InboxRow {
  const change = evidence.change ?? 'changed';
  const name = `example-${n}`;
  return {
    id: `discovery:claude_code:skill:${name}`,
    kind: 'discoveries',
    priority: 7,
    deadline: null,
    requested_at: '2026-01-01T10:00:00Z',
    decided_at: null,
    revision: `r${n}`,
    eligible: true,
    title: `${change === 'new' ? 'New' : 'Changed'} skill: ${name}`,
    detail: 'Claude Code · 2 devices',
    evidence: {
      agent_kind: 'claude_code',
      extension_kind: 'skill',
      extension_id: name,
      name,
      devices: 2,
      change,
      changed_at: '2026-01-03T10:00:00Z',
      decided_at: '2026-01-02T10:00:00Z',
      first_seen_at: '2026-01-01T10:00:00Z',
      approval_state: change === 'new' ? 'unknown' : 'approved',
      effective_state: change === 'new' ? 'unknown' : 'content_changed',
      decision_revision: change === 'new' ? 0 : 1,
      content_hash: hashOf(n),
      open_versions: 1,
      baseline_hash: change === 'new' ? null : hashOf(9),
      baseline_text: change !== 'new',
      text: { state: 'full', stored: 1, entries: 1, withheld: 0, reason: null },
      ...evidence,
    } as unknown as Record<string, unknown>,
    case_id: null,
    fingerprint: null,
    state: 'waiting',
    ...extra,
  };
}

/** The stored text of one version. */
export function storedText(
  hash: string,
  text: string,
  change: Partial<ExtensionContent> = {}
): ExtensionContent {
  return {
    extension_kind: 'skill',
    content_hash: hash,
    files: [
      {
        path: 'SKILL.md',
        sha256: hash.slice(7),
        size: text.length,
        status: 'stored',
        text,
        redactions: {},
        verified: true,
      },
    ],
    hooks: [],
    withheld: null,
    verification: 'verified',
    redacted: false,
    redaction_count: 0,
    withheld_count: 0,
    stored_bytes: text.length,
    redaction_rules: null,
    collector_version: null,
    first_stored_at: '2026-01-01T10:00:00Z',
    last_reported_at: '2026-01-01T10:00:00Z',
    retention_days: 90,
    ...change,
  };
}

/** The preflight answer for a row, as the review read gives it. */
export function reviewOf(
  row: InboxRow,
  change: Record<string, unknown> = {}
): Record<string, unknown> {
  const e = row.evidence as unknown as DiscoveryEvidence;
  const key = {
    agent_kind: e.agent_kind,
    extension_kind: e.extension_kind,
    extension_id: e.extension_id,
  };
  const known = e.change === 'changed';
  return {
    ...key,
    account: 'Example',
    revision: e.decision_revision,
    evidence_revision: `evidence-${e.extension_id}`,
    approval: known
      ? {
          ...key,
          approval_state: 'approved',
          revision: e.decision_revision,
          version_constraint: '>=1.0.0',
          pins: [{ content_hash: hashOf(9) }],
        }
      : null,
    hashes: [e.content_hash],
    missing_hashes: 0,
    files: [],
    devices: [],
    decidable: true,
    ...change,
  };
}

/** The result of a check as the list carries it. Without changes: no risk. */
export function riskCheck(change: Partial<RiskCheck> = {}): RiskCheck {
  const done = {
    status: 'done',
    risk: 'none',
    coverage: 'full',
    categories: [],
    model: 'Example model',
    checked_at: '2026-01-04T10:00:00Z',
    failure: null,
    ...change,
  } as Omit<RiskCheck, 'clear'>;
  return {
    clear:
      done.status === 'done' &&
      done.risk === 'none' &&
      done.coverage === 'full',
    ...done,
  };
}

/** What is left to check, with nothing checked unless `counts` says so. */
export function riskOverview(
  counts: Partial<RiskOverview['counts']> = {},
  change: Partial<RiskOverview> = {}
): RiskOverview {
  const all = {
    unchecked: 0,
    checking: 0,
    clear: 0,
    look: 0,
    high: 0,
    partial: 0,
    failed: 0,
    unreadable: 0,
    no_version: 0,
    own: 0,
    ...counts,
  };
  return {
    auto_check: false,
    can_change_auto: true,
    model_id: 'model-1',
    model_name: 'Example model',
    included_model: false,
    counts: all,
    to_check: all.unchecked + all.failed,
    input_tokens: 118_000,
    output_tokens: 6_000,
    cost_usd: 0.12,
    problem: null,
    last_failure: null,
    ...change,
  };
}
