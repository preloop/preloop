import { memberName } from './member-name';
import {
  getClassifierStatus,
  getPolicyNoticeSummary,
  type ClassifierStatusEntry,
  type PolicyBlockSummary,
  type PolicyNoticeRuleSummary,
} from '../api';
import type { AttentionItem } from './attention';

/**
 * Attention cards for model I/O rules with the `notify` action (#959).
 *
 * One card per rule with hits in the last seven days. The fingerprint is the
 * rule plus its newest hit, so dismissing a card hides it until the rule
 * matches again. Kept out of attention.ts so the rules for other kinds stay
 * untouched.
 */

/** Where a notice card links: the model content rules on the Policies page. */
export const POLICY_NOTICE_HREF = '/console/policies';

/** Structural shape of one summary row; the API type is assignable. */
export type AttentionPolicyNotice = Pick<
  PolicyNoticeRuleSummary,
  | 'rule_id'
  | 'rule_description'
  | 'target'
  | 'count'
  | 'last_hit_id'
  | 'last_hit_at'
  | 'last_excerpt'
  | 'last_username'
  | 'last_display_name'
  | 'last_latency_ms'
  | 'last_cache_hit'
>;

/** What a notice card shows when it is expanded. */
export interface AttentionPolicyNoticeEvidence {
  ruleId: string;
  target: string;
  count: number;
  lastAt: string | null;
  lastExcerpt: string | null;
  /** The name to show for whoever caused the last match. */
  lastBy: string | null;
}

function targetLabel(target: string): string {
  return (
    (
      {
        'tool.args': 'tool inputs',
        'tool.result': 'tool results',
        'model.request': 'model requests',
        'model.response': 'model responses',
      } as Record<string, string>
    )[target] || 'activity'
  );
}

/** " Last verdict 42 ms (cached)." or "" when no classifier ran. */
export function verdictTiming(
  latency: number | null | undefined,
  cached: boolean | null | undefined
): string {
  if (typeof latency !== 'number') return '';
  const source =
    cached === true ? ' (cached)' : cached === false ? ' (fresh)' : '';
  return `. Last verdict ${Math.round(latency)} ms${source}.`;
}

export function policyNoticeItems(
  notices: AttentionPolicyNotice[]
): AttentionItem[] {
  return notices
    .filter((notice) => notice.rule_id && notice.count > 0)
    .map((notice) => {
      const times = notice.count === 1 ? 'once' : `${notice.count} times`;
      return {
        id: `policy:${notice.rule_id}`,
        kind: 'policy',
        severity: 'warning',
        title: notice.rule_description || notice.rule_id,
        detail:
          `Notify rule ${notice.rule_id} matched ${targetLabel(
            notice.target
          )} ${times} in the last 7 days` +
          verdictTiming(notice.last_latency_ms, notice.last_cache_hit),
        href: POLICY_NOTICE_HREF,
        at: notice.last_hit_at || null,
        action: { label: 'Review rule', href: POLICY_NOTICE_HREF },
        fingerprint: `${notice.rule_id}|${notice.last_hit_id}`,
        dismissable: true,
        evidence: {
          policyNotice: {
            ruleId: notice.rule_id,
            target: notice.target,
            count: notice.count,
            lastAt: notice.last_hit_at || null,
            lastExcerpt: notice.last_excerpt ?? null,
            lastBy:
              memberName({
                display_name: notice.last_display_name,
                username: notice.last_username,
              }) || null,
          },
        },
      } satisfies AttentionItem;
    });
}

/**
 * The summary for the Attention inputs. A failure (403 for an operator who
 * cannot view policies, an older server without the endpoint) yields no cards
 * rather than failing the page.
 */
export async function loadPolicyNotices(): Promise<AttentionPolicyNotice[]> {
  return (await loadPolicyNoticeData()).notices;
}

/**
 * Notices and blocks from one summary request, so the Attention inputs (and
 * the Overview that shares them) add no request for blocks. A failure
 * yields neither rather than failing the page.
 */
export async function loadPolicyNoticeData(): Promise<{
  notices: AttentionPolicyNotice[];
  blocks: AttentionPolicyBlock[];
}> {
  try {
    const summary = await getPolicyNoticeSummary(7, { includeBlocks: true });
    return {
      notices: Array.isArray(summary?.rules) ? summary.rules : [],
      blocks: Array.isArray(summary?.blocks) ? summary.blocks : [],
    };
  } catch {
    return { notices: [], blocks: [] };
  }
}

/** Where a classifier card links: the Sensitive data tab of Policies. */
export const CLASSIFIER_STATUS_HREF = '/console/policies?tab=sensitive-data';

/** Structural shape of one classifier status row; the API type is assignable. */
export type AttentionClassifierStatus = Pick<
  ClassifierStatusEntry,
  'name' | 'model' | 'problem' | 'blocked_unavailable_last_hour'
>;

/**
 * One card per classifier that failed closed in the last hour (#2760 §6).
 *
 * A dead local model blocks every request its rules cover; the card makes
 * that visible. The fingerprint carries the hour's count, so dismissing a
 * card hides it until the count changes.
 */
export function classifierUnavailableItems(
  statuses: AttentionClassifierStatus[]
): AttentionItem[] {
  return statuses
    .filter((entry) => entry.name && entry.blocked_unavailable_last_hour > 0)
    .map((entry) => {
      const count = entry.blocked_unavailable_last_hour;
      const requests = count === 1 ? '1 request' : `${count} requests`;
      return {
        id: `classifier:${entry.name}`,
        kind: 'policy',
        severity: 'critical',
        title: `Classifier ${entry.name} unavailable: ${requests} blocked in the last hour`,
        detail:
          `Rules using ${entry.name} (model ${entry.model}) fail closed while ` +
          'the classifier cannot answer' +
          (entry.problem ? ` (${entry.problem.replace(/_/g, ' ')}).` : '.'),
        href: CLASSIFIER_STATUS_HREF,
        at: null,
        action: { label: 'Open sensitive data', href: CLASSIFIER_STATUS_HREF },
        fingerprint: `${entry.name}|${count}`,
        dismissable: true,
      } satisfies AttentionItem;
    });
}

/**
 * Classifier status for the Attention inputs. A failure (403, an older
 * server) yields no cards rather than failing the page.
 */
export async function loadClassifierStatus(): Promise<
  AttentionClassifierStatus[]
> {
  try {
    const status = await getClassifierStatus({ attention: true });
    return Array.isArray(status?.classifiers) ? status.classifiers : [];
  } catch {
    return [];
  }
}

/** Where a block card's action goes: policy deny events in the audit log. */
export const POLICY_BLOCKS_AUDIT_HREF = '/console/audit?event_type=policy_deny';

/** Structural shape of one block row; the API type is assignable. */
export type AttentionPolicyBlock = Pick<
  PolicyBlockSummary,
  | 'rule_id'
  | 'rule_description'
  | 'target'
  | 'classifier_name'
  | 'category'
  | 'agent_ref'
  | 'count'
  | 'last_hit_id'
  | 'last_hit_at'
  | 'last_latency_ms'
  | 'last_cache_hit'
  | 'avg_latency_ms'
>;

function agentLabel(ref: string | null | undefined): string {
  if (!ref) return 'an unknown agent';
  const [, id] = ref.split(':', 2);
  return id || ref;
}

/**
 * One card per rule, category and agent whose classifier or sensitive-data
 * rule blocked something in the last seven days.
 *
 * The card links to the rule settings (the Sensitive data tab for
 * classifier and tool rules, Policies for plain model I/O rules), which
 * every policy viewer can open;
 * the action opens the deny events in the audit log for those who can read
 * it. The fingerprint is the newest block, so a dismissed card comes back
 * on the next block.
 */
export function policyBlockItems(
  blocks: AttentionPolicyBlock[]
): AttentionItem[] {
  return blocks
    .filter((block) => block.rule_id && block.count > 0)
    .map((block) => {
      const times = block.count === 1 ? 'once' : `${block.count} times`;
      const toolRule = block.target.startsWith('tool.');
      const what = block.classifier_name
        ? `Classifier ${block.classifier_name}`
        : toolRule
          ? 'Sensitive data rule'
          : 'Model I/O rule';
      // Classifiers and tool rules live on the Sensitive data tab; plain
      // model I/O rules on the Policies page.
      const ruleHref =
        block.classifier_name || toolRule
          ? CLASSIFIER_STATUS_HREF
          : POLICY_NOTICE_HREF;
      const category = block.category ? ` as ${block.category}` : '';
      const average =
        typeof block.avg_latency_ms === 'number'
          ? ` Mean verdict ${block.avg_latency_ms} ms.`
          : '';
      return {
        id: `policy-block:${block.rule_id}|${block.target}|${
          block.category || ''
        }|${block.agent_ref || ''}`,
        kind: 'policy',
        severity: 'warning',
        title: `${what} blocked ${agentLabel(block.agent_ref)} ${times}${category}`,
        detail:
          `Rule ${block.rule_id} denied ${targetLabel(block.target)} in the ` +
          'last 7 days' +
          verdictTiming(block.last_latency_ms, block.last_cache_hit) +
          average,
        href: ruleHref,
        at: block.last_hit_at || null,
        action: { label: 'View blocks', href: POLICY_BLOCKS_AUDIT_HREF },
        fingerprint: block.last_hit_id,
        dismissable: true,
      } satisfies AttentionItem;
    });
}
