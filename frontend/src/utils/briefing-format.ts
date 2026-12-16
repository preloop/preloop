/**
 * Words and numbers for Home's six closed rows. Pure functions of one
 * section read, so each row says the same thing in tests, on a cached paint
 * and after a refresh. A missing measurement is said to be missing; it is
 * never shown as zero, clean or flat.
 */
import type {
  ActivityDetails,
  ActivityItem,
  BriefingRange,
  BriefingSection,
  BudgetFact,
  ComplianceDetails,
  ComplianceItem,
  DeliveryDetails,
  DeliveryItem,
  GatewayDetails,
  InventoryDetails,
  InventoryTab,
  UsageDetails,
  UsageUnit,
} from '../console-briefing-api';
import { formatCount } from './count-format';
import { formatUsd } from './money';

export interface RowText {
  /** The tabular headline, e.g. "$1,284.00 est." */
  headline: string;
  /** A quiet second line under the headline, e.g. "of $2,000.00". */
  sub?: string;
  /** One sentence that says what matters. */
  sentence: string;
}

export const RANGE_WORDS: Record<BriefingRange, string> = {
  '24h': 'the last 24 hours',
  '7d': 'the last 7 days',
  '30d': 'the last 30 days',
  '1y': 'the last year',
};

export const RANGE_LABEL: Record<BriefingRange, string> = {
  '24h': '24h',
  '7d': '7d',
  '30d': '30d',
  '1y': '1y',
};

export function plural(n: number, one: string, many = one + 's'): string {
  return `${formatCount(n)} ${n === 1 ? one : many}`;
}

/** "+12% vs the previous 30d", or nothing when the prior was not measured. */
export function priorDelta(
  current: number | null | undefined,
  prior: number | null | undefined,
  range: BriefingRange
): string | null {
  if (current == null || prior == null) return null;
  if (prior === 0)
    return current === 0 ? `Same as the previous ${range}` : null;
  const change = Math.round(((current - prior) / prior) * 100);
  if (change === 0) return `Same as the previous ${range}`;
  return `${change > 0 ? '+' : '−'}${Math.abs(change)}% vs the previous ${range}`;
}

/**
 * The budget that may sit beside the headline: same scope (account) and the
 * same period as the selected range, with complete pricing.
 */
export function matchingLimit(
  details: UsageDetails,
  coverage: Record<string, unknown>
): number | null {
  if (Number(coverage.unpriced ?? 0) > 0) return null;
  const budget = (details.budgets ?? []).find(
    (b) => b.matches_range && !b.subject_id && (b.hard ?? b.soft) != null
  );
  return budget ? ((budget.hard ?? budget.soft) as number) : null;
}

export const PERIOD_WORDS: Record<string, string> = {
  daily: 'Daily',
  weekly: 'Weekly',
  monthly: 'Monthly',
  quarterly: 'Quarterly',
  yearly: 'Yearly',
  annual: 'Yearly',
};

export function periodWord(period: string): string {
  return (
    PERIOD_WORDS[period] ?? period.charAt(0).toUpperCase() + period.slice(1)
  );
}

/** The calendar budget shown in the closed row when no range limit applies. */
export function calendarBudget(details: UsageDetails): BudgetFact | null {
  return (
    (details.budgets ?? []).find(
      (b) => !b.subject_id && !b.matches_range && (b.hard ?? b.soft) != null
    ) ?? null
  );
}

export function usageText(
  data: BriefingSection<UsageDetails>,
  unit: UsageUnit
): RowText {
  const current = data.details.current;
  const range = data.range;
  const limit = matchingLimit(data.details, data.coverage);
  const unpriced = Number(data.coverage.unpriced ?? 0);
  const tokens = current?.tokens;
  const dollars = current?.dollars;
  const spend =
    dollars == null
      ? unpriced
        ? 'Price unavailable'
        : 'No spend yet'
      : `${formatUsd(dollars)} est.`;
  const tokensWords =
    tokens == null ? 'Tokens unavailable' : plural(tokens, 'token');
  if (!current) {
    const budget = calendarBudget(data.details);
    return {
      headline: 'Budgets',
      sentence: budget
        ? `${periodWord(budget.period)} limit ${formatUsd(budget.hard ?? budget.soft)}.`
        : 'No metered usage in ' + RANGE_LABEL[range] + '.',
    };
  }
  if (!current.requests)
    return {
      headline: 'No model traffic',
      sentence: `No model traffic in ${RANGE_WORDS[range]}.`,
    };
  const gap = unpriced
    ? ` ${plural(unpriced, 'request')} without a price.`
    : '';
  if (unit === 'tokens')
    return {
      headline: tokensWords,
      sentence:
        dollars == null
          ? `${spend} in ${RANGE_LABEL[range]}.${gap}`
          : `${spend}${limit != null ? ` of ${formatUsd(limit)}` : ''} in ${RANGE_LABEL[range]}.${gap}`,
    };
  return {
    headline: spend,
    sub:
      limit != null && dollars != null ? `of ${formatUsd(limit)}` : undefined,
    sentence:
      tokens == null
        ? `Token counts unavailable in ${RANGE_LABEL[range]}.${gap}`
        : `${tokensWords} used in ${RANGE_LABEL[range]}.${gap}`,
  };
}

const KIND_NOUN: Record<ActivityItem['kind'], string> = {
  tool: 'tool call',
  approval: 'approval',
  run: 'run',
  session: 'session',
  audit: 'event',
};

export const FAILED_STATES = new Set([
  'error',
  'failed',
  'failure',
  'denied',
  'blocked',
  'expired',
  'timeout',
  'timed_out',
  'cancelled',
  'canceled',
  'FAILED',
  'ERROR',
  'TIMEOUT',
  'CANCELLED',
]);

export function failed(status: string | null | undefined): boolean {
  return !!status && FAILED_STATES.has(status);
}

/** Today's console words for raw states. */
export function statusWord(status: string | null | undefined): string {
  if (!status) return '';
  const lower = status.toLowerCase();
  const words: Record<string, string> = {
    executed: 'ran',
    success: 'ran',
    succeeded: 'succeeded',
    approved: 'approved',
    denied: 'denied',
    declined: 'denied',
    expired: 'expired',
    pending: 'waiting',
    held: 'held',
    failed: 'failed',
    error: 'failed',
    timeout: 'timed out',
    timed_out: 'timed out',
    running: 'running',
    queued: 'queued',
    active: 'active',
    ended: 'ended',
    blocked: 'blocked',
    cancelled: 'cancelled',
    canceled: 'cancelled',
  };
  return words[lower] ?? lower.replace(/_/g, ' ');
}

/** Audit actions in people's words; unknown actions keep their own name. */
export const AUDIT_WORDS: Record<string, string> = {
  policy_deny: 'A rule blocked a call',
  redaction_applied: 'A record was redacted',
  approval_approved: 'An approval was given',
  approval_denied: 'An approval was denied',
  approval_expired: 'An approval expired',
  approval_tool_executed: 'An approved call ran',
  budget_limit_reached: 'A budget limit was reached',
};

/** Tool and action names as people say them: `stripe_create_refund` stays code. */
export function subjectWords(
  item: Pick<ActivityItem, 'kind' | 'subject'>
): string {
  const subject = item.subject?.trim();
  if (item.kind === 'session') return 'A session';
  if (!subject) return `A ${KIND_NOUN[item.kind]}`;
  if (item.kind === 'audit')
    return AUDIT_WORDS[subject] ?? subject.replace(/[._]/g, ' ');
  return subject;
}

/** One case sentence, e.g. "support-agent ran stripe_refund (×12)". */
export function activitySentence(item: ActivityItem): string {
  const who = item.agent_name ? item.agent_name + ' · ' : '';
  const what = subjectWords(item);
  const state = statusWord(item.status);
  switch (item.kind) {
    case 'tool':
      return `${who}${what}${state ? ' ' + state : ''}`;
    case 'approval':
      return `${who}Approval for ${what}${state ? ' ' + state : ''}`;
    case 'run':
      return `${what} run ${state || 'started'}`;
    case 'session':
      return `${who}Session ${state || 'active'}`;
    default:
      return `${who}${what.charAt(0).toUpperCase()}${what.slice(1)}`;
  }
}

export function activityText(
  data: BriefingSection<ActivityDetails, ActivityItem>
): RowText {
  const counts = data.details.counts;
  const range = RANGE_LABEL[data.range];
  const headline =
    (data.coverage.floor ? 'At least ' : '') +
    (data.unit === 'calls'
      ? plural(data.headline ?? 0, 'call')
      : plural(data.headline ?? 0, 'case'));
  const failure = data.items.find((item) => failed(item.status));
  if (failure) return { headline, sentence: activitySentence(failure) + '.' };
  if (counts?.errors)
    return {
      headline,
      sentence: `${plural(counts.errors, 'call')} failed in ${range}.`,
    };
  const newest = data.items[0];
  return {
    headline,
    sentence: newest
      ? activitySentence(newest) + '.'
      : `Nothing happened in ${range}.`,
  };
}

export const OUTPUT_WORDS: Record<string, [string, string]> = {
  pull_request: ['pull request', 'pull requests'],
  merge_request: ['merge request', 'merge requests'],
  review: ['review', 'reviews'],
  issue: ['issue', 'issues'],
  artifact: ['artifact', 'artifacts'],
  outcome: ['outcome', 'outcomes'],
};

export function outputWords(kind: string, n: number): string {
  const [one, many] = OUTPUT_WORDS[kind] ?? [
    kind.replace(/_/g, ' '),
    kind.replace(/_/g, ' '),
  ];
  return plural(n, one, many);
}

export function deliveryText(
  data: BriefingSection<DeliveryDetails, DeliveryItem>
): RowText {
  const d = data.details;
  const headline = plural(data.headline ?? 0, 'output');
  const floor = data.coverage.floor ? 'At least ' : '';
  if (!data.headline)
    return { headline, sentence: `No outputs in ${RANGE_LABEL[data.range]}.` };
  if (d.per_output_usd != null) {
    const top = Object.entries(d.counts ?? {}).sort((a, b) => b[1] - a[1])[0];
    const noun =
      top && top[1] === data.headline ? OUTPUT_WORDS[top[0]]?.[1] : null;
    const label = noun
      ? noun.charAt(0).toUpperCase() + noun.slice(1)
      : 'Outputs';
    return {
      headline: floor ? floor + headline.toLowerCase() : headline,
      sentence: `${label} cost ${formatUsd(d.per_output_usd)} est. each.`,
    };
  }
  const parts = Object.entries(d.counts ?? {})
    .filter(([, n]) => n > 0)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 2)
    .map(([kind, n]) => outputWords(kind, n));
  return {
    headline: floor ? floor + headline.toLowerCase() : headline,
    sentence: parts.length ? parts.join(' and ') + '.' : 'Outputs recorded.',
  };
}

export const CHECK_WORDS: Record<string, [string, string]> = {
  'not-onboarded': [
    'discovered agent not onboarded',
    'discovered agents not onboarded',
  ],
  'outside-runner': [
    'agent outside a required runner',
    'agents outside a required runner',
  ],
  'unapproved-extensions': [
    'unapproved extension loaded',
    'unapproved extensions loaded',
  ],
  'over-hard-budget': ['agent over hard budget', 'agents over hard budget'],
  'over-soft-budget': ['agent over soft budget', 'agents over soft budget'],
  redactions: ['record redacted', 'records redacted'],
  'policy-blocks': ['policy block', 'policy blocks'],
};

export const CHECK_NAME: Record<string, string> = {
  'not-onboarded': 'agent onboarding',
  'outside-runner': 'required runners',
  'unapproved-extensions': 'extensions',
  'over-hard-budget': 'hard budgets',
  'over-soft-budget': 'soft budgets',
  redactions: 'redactions',
  'policy-blocks': 'policy blocks',
};

export const COVERAGE_WORDS: Record<string, string> = {
  measured: 'Checked',
  partial: 'Partly measured',
  unmeasured: 'Not measured yet',
  unavailable: 'Could not check',
  unsupported: 'Not available here',
  not_configured: 'Not configured',
};

export function checkLine(item: ComplianceItem): string {
  const [one, many] = CHECK_WORDS[item.id] ?? [item.id, item.id];
  if (item.value == null)
    return `${CHECK_NAME[item.id] ?? item.id}: ${COVERAGE_WORDS[item.state] ?? item.state}`;
  const prefix = item.state === 'partial' ? 'At least ' : '';
  return `${prefix}${formatCount(item.value)} ${item.value === 1 ? one : many}`;
}

export function complianceText(
  data: BriefingSection<ComplianceDetails, ComplianceItem>
): RowText {
  const findings = data.items.filter((i) => (i.value ?? 0) > 0);
  const partial = !!data.details.partial;
  const headline =
    data.headline == null
      ? 'Incomplete'
      : data.headline === 0
        ? 'No findings'
        : plural(data.headline, 'finding');
  if (findings.length) {
    const first = findings[0];
    const line = checkLine(first);
    return {
      headline,
      sentence: line.charAt(0).toUpperCase() + line.slice(1) + '.',
    };
  }
  if (partial)
    return { headline, sentence: 'Some checks could not be measured.' };
  return {
    headline,
    sentence: `All ${plural(data.details.checked?.length ?? data.items.length, 'check')} clear.`,
  };
}

export function gatewayText(data: BriefingSection<GatewayDetails>): RowText {
  const planes = data.details.planes ?? {};
  const model = planes.model;
  const tool = planes.tool;
  const headline =
    data.unit === 'calls'
      ? plural(data.headline ?? 0, 'tool call')
      : plural(data.headline ?? 0, 'request');
  let sentence: string;
  if (model?.served && tool?.served)
    sentence = 'Both endpoints served traffic.';
  else if (model?.served)
    sentence = tool
      ? 'The model gateway served traffic; the tool firewall was idle.'
      : 'The model gateway served traffic.';
  else if (tool?.served)
    sentence = model
      ? 'The tool firewall served traffic; the model gateway was idle.'
      : 'The tool firewall served traffic.';
  else
    sentence = data.details.active_keys
      ? `No traffic yet. ${plural(data.details.active_keys, 'active key')}.`
      : 'No traffic yet.';
  const failures = (model?.failed ?? 0) + (tool?.failed ?? 0);
  if (failures && (model?.served || tool?.served))
    sentence += ` ${plural(failures, 'request')} failed.`;
  return { headline, sentence };
}

export const TAB_WORDS: Record<InventoryTab, [string, string, string]> = {
  agents: ['agent', 'agents', 'Agents'],
  flows: ['flow', 'flows', 'Flows'],
  models: ['model', 'models', 'Models'],
  tools: ['tool', 'tools', 'Tools'],
  people: ['person', 'people', 'People'],
  devices: ['device', 'devices', 'Devices'],
};

export function inventoryText(
  data: BriefingSection<InventoryDetails>
): RowText {
  const counts = data.details.counts ?? {};
  const first = data.details.first;
  const headline = first
    ? plural(counts[first] ?? 0, TAB_WORDS[first][0], TAB_WORDS[first][1])
    : Object.values(counts).some((n) => n == null)
      ? 'Count unavailable'
      : 'Nothing yet';
  const others = (Object.entries(counts) as [InventoryTab, number | null][])
    .filter(([tab, n]) => tab !== first && n)
    .slice(0, 3)
    .map(([tab, n]) =>
      plural(n as number, TAB_WORDS[tab][0], TAB_WORDS[tab][1])
    );
  return {
    headline,
    sentence: others.length
      ? others.join(', ') + '.'
      : 'Open a list to see who uses what.',
  };
}

/** The text equivalent of a miniature trend for the same measure and range. */
export function trendLabel(
  name: string,
  series: readonly (number | null)[] | undefined,
  range: BriefingRange
): string {
  const values = (series ?? []).filter((v): v is number => v != null);
  if (values.length < 2) return `${name}: no history yet`;
  const first = values[0];
  const last = values[values.length - 1];
  const peak = Math.max(...values);
  const direction =
    last > first ? 'rising' : last < first ? 'falling' : 'level';
  return `${name} over ${RANGE_WORDS[range]}: ${direction}, from ${formatCount(first)} to ${formatCount(last)}, peak ${formatCount(peak)}`;
}
