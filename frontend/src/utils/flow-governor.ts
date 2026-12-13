/**
 * The account flow governor (#2542) as the console reads and writes it.
 *
 * The governor is one account-wide policy: a short list of rules that, while
 * any of them matches, hold every flow whose pre-check says
 * `governor: obey`. A held run is recorded as a SKIPPED execution with the
 * reason `held`. The settings card, the flow form, the executions lists and
 * the Attention page all describe the same policy, so its words live here.
 */

export const GOVERNOR_RULE_TYPES = [
  'open_pull_requests',
  'default_branch_ci',
  'ci_queue',
] as const;

export type GovernorRuleType = (typeof GOVERNOR_RULE_TYPES)[number];

export const GOVERNOR_RULE_TYPE_LABELS: Record<GovernorRuleType, string> = {
  open_pull_requests: 'Open pull requests',
  default_branch_ci: 'Default branch CI',
  ci_queue: 'CI queue',
};

/** Most rules one policy may hold (server: MAX_GOVERNOR_RULES). */
export const MAX_GOVERNOR_RULES = 8;
/** Largest `min_count` of an open pull requests rule. */
export const MAX_GOVERNOR_MIN_COUNT = 50;
/** What a policy that was never saved reads as. */
export const DEFAULT_ESCALATE_AFTER_HOURS = 6;

export interface GovernorRule {
  id: string;
  type: GovernorRuleType | string;
  [key: string]: unknown;
}

/** The writable part of the policy (PUT body, evaluate draft). */
export interface GovernorPolicyDraft {
  enabled: boolean;
  escalate_after_hours: number | null;
  rules: GovernorRule[];
}

/** What a hold records: the rule, what it measured and the limit. */
export interface GovernorHoldDetail {
  held_by?: string | null;
  rule_type?: string | null;
  measured?: unknown;
  threshold?: unknown;
  repository?: string | null;
  policy_revision?: number | null;
  [key: string]: unknown;
}

export interface GovernorActiveHold {
  flow_id: string;
  flow_name?: string | null;
  held_by?: string | null;
  held_since?: string | null;
  governor?: GovernorHoldDetail | null;
}

/** `GET /flow-governor`. */
export interface GovernorPolicy extends GovernorPolicyDraft {
  revision: number;
  updated_at?: string | null;
  active_holds?: GovernorActiveHold[];
}

export interface GovernorFlowEvaluation {
  flow_id: string;
  flow_name?: string | null;
  action: 'held' | 'pass' | 'error' | string;
  held_by?: string | null;
  summary?: string | null;
  error_message?: string | null;
  rules?: Record<string, { matched?: boolean; count?: number } & object>;
  governor?: GovernorHoldDetail | null;
}

/** `POST /flow-governor/evaluate`. Nothing was recorded. */
export interface GovernorEvaluation {
  policy_revision: number;
  flows: GovernorFlowEvaluation[];
  /** More governed flows exist than one dry run evaluates. */
  truncated: boolean;
}

/** The policy an account without a saved one reads as. */
export function emptyGovernorPolicy(): GovernorPolicy {
  return {
    enabled: false,
    escalate_after_hours: DEFAULT_ESCALATE_AFTER_HOURS,
    rules: [],
    revision: 0,
    updated_at: null,
    active_holds: [],
  };
}

/**
 * A fresh rule of a type with an id no other rule uses, pre-filled with the
 * recommended values (#2542 section 8): failing required checks, a cap of
 * six open bot pull requests, a queue of 20 runs or 30 minutes.
 */
export function newGovernorRule(
  type: GovernorRuleType,
  existing: GovernorRule[]
): GovernorRule {
  const taken = new Set(existing.map((rule) => rule.id));
  const base =
    type === 'open_pull_requests'
      ? 'bot_pr_cap'
      : type === 'default_branch_ci'
        ? 'red_main'
        : 'ci_queue';
  let id = base;
  for (let n = 2; taken.has(id); n += 1) id = `${base}_${n}`;
  return changeGovernorRuleType({ id, type }, type);
}

/** The same rule under another type, with that type's defaults. */
export function changeGovernorRuleType(
  rule: GovernorRule,
  type: GovernorRuleType
): GovernorRule {
  switch (type) {
    case 'default_branch_ci':
      return { id: rule.id, type, state: 'failing', required_only: true };
    case 'open_pull_requests':
      return {
        id: rule.id,
        type,
        authors: { include: ['preloop[bot]'], exclude: [] },
        include_drafts: false,
        min_count: 6,
      };
    case 'ci_queue':
    default:
      return {
        id: rule.id,
        type,
        max_queued: 20,
        max_oldest_minutes: 30,
        workflows: [],
      };
  }
}

const ID_PATTERN = /^[a-z0-9][a-z0-9_-]{0,39}$/;

function positiveIntOrNull(value: unknown): boolean {
  return (
    value === null ||
    value === undefined ||
    (Number.isInteger(Number(value)) && Number(value) >= 1)
  );
}

/** The first problem with a draft, in words, or null when it can be sent. */
export function governorDraftError(draft: GovernorPolicyDraft): string | null {
  const rules = draft.rules || [];
  if (rules.length > MAX_GOVERNOR_RULES) {
    return `The governor holds at most ${MAX_GOVERNOR_RULES} rules.`;
  }
  if (draft.enabled && !rules.length) {
    return 'Add at least one rule, or switch the governor off.';
  }
  const hours = draft.escalate_after_hours;
  if (hours !== null && hours !== undefined) {
    if (!Number.isInteger(hours) || hours < 1) {
      return 'Escalate after must be a whole number of hours, or blank.';
    }
  }
  const seen = new Set<string>();
  for (const rule of rules) {
    if (!ID_PATTERN.test(rule.id || '')) {
      return `Rule name "${rule.id || ''}" must start with a lower-case letter or digit and use only a-z, 0-9, "-" and "_" (40 characters at most).`;
    }
    if (seen.has(rule.id)) return `Two rules are named "${rule.id}".`;
    seen.add(rule.id);
    if (rule.type === 'open_pull_requests') {
      const count = Number(rule.min_count);
      if (
        !Number.isInteger(count) ||
        count < 1 ||
        count > MAX_GOVERNOR_MIN_COUNT
      ) {
        return `${rule.id}: hold at must be a whole number from 1 to ${MAX_GOVERNOR_MIN_COUNT}.`;
      }
    }
    if (rule.type === 'ci_queue') {
      const queued = rule.max_queued;
      const minutes = rule.max_oldest_minutes;
      if (
        (queued === null || queued === undefined) &&
        (minutes === null || minutes === undefined)
      ) {
        return `${rule.id}: set a queued run limit, an oldest run limit, or both.`;
      }
      if (!positiveIntOrNull(queued) || !positiveIntOrNull(minutes)) {
        return `${rule.id}: limits must be whole numbers of at least 1.`;
      }
    }
  }
  return null;
}

/** The PUT / evaluate body of a policy (drops revision and holds). */
export function governorDraftOf(
  policy: GovernorPolicyDraft
): GovernorPolicyDraft {
  return {
    enabled: Boolean(policy.enabled),
    escalate_after_hours:
      policy.escalate_after_hours === undefined
        ? null
        : policy.escalate_after_hours,
    rules: policy.rules || [],
  };
}

function numberText(value: unknown): string {
  if (typeof value === 'number') return value.toLocaleString();
  if (typeof value === 'string') return value;
  return '';
}

/**
 * What a hold measured, short: "8 open, cap 6", "24 queued, cap 20",
 * "CI failing". Empty when the detail carries nothing readable.
 */
export function governorMeasureText(
  detail: GovernorHoldDetail | null | undefined
): string {
  if (!detail) return '';
  const measured = numberText(detail.measured);
  const threshold = numberText(detail.threshold);
  switch (detail.rule_type) {
    case 'open_pull_requests':
      return measured && threshold
        ? `${measured} open pull requests, cap ${threshold}`
        : measured
          ? `${measured} open pull requests`
          : '';
    case 'ci_queue':
      return measured && threshold
        ? `${measured} queued, cap ${threshold}`
        : measured
          ? `${measured} queued`
          : '';
    case 'default_branch_ci':
      return measured ? `CI ${measured}` : 'CI failing';
    default:
      return measured && threshold ? `${measured}, cap ${threshold}` : measured;
  }
}

/** A held row's facts, from whichever shape the row carries. */
export interface HeldRowFacts {
  /** The governor detail when the row has the full decision document. */
  governor?: GovernorHoldDetail | null;
  /** The skip summary, "Held by bot_pr_cap: 8 open pull requests, cap 6". */
  summary?: string | null;
  /** When the hold began: the folded row's first skip, else the start. */
  since?: string | null;
}

/** "09:10" today, "Dec 12, 09:10" on another day; empty when unreadable. */
export function shortTime(value: string | null | undefined): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  return sameDay
    ? date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
    : date.toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
}

const SUMMARY_PATTERN = /^Held by ([^:\s]+):\s*(.+)$/;

/**
 * "Held by bot_pr_cap since 09:10 (8 open, cap 6)".
 *
 * List rows carry only the summary, so the rule and the measure are read
 * back from it; the execution page has the governor object and uses it.
 */
export function governorHeldLine(facts: HeldRowFacts): string {
  const summary = (facts.summary || '').trim();
  const parsed = SUMMARY_PATTERN.exec(summary);
  const rule = facts.governor?.held_by || parsed?.[1] || '';
  const measure = governorMeasureText(facts.governor) || parsed?.[2] || '';
  const since = shortTime(facts.since);
  return [
    rule ? `Held by ${rule}` : 'Held by the account governor',
    since ? ` since ${since}` : '',
    measure ? ` (${measure})` : '',
  ].join('');
}

/** `precheck.governor` on a flow: "obey" or "exempt" (the default). */
export function obeysGovernor(
  precheck: { governor?: unknown } | null | undefined
): boolean {
  return precheck?.governor === 'obey';
}

/**
 * `precheck.governor` in a decision document is the hold detail on a held
 * run and the flow's "obey" / "exempt" setting on any other decision.
 */
export function governorDetailOf(value: unknown): GovernorHoldDetail | null {
  return value && typeof value === 'object'
    ? (value as GovernorHoldDetail)
    : null;
}
