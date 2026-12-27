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
  GatewayPlane,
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
  /** One sentence that says whether this is OK, and why not. */
  sentence: string;
  /** What a person can do about it, when something needs doing. */
  action?: RowAction;
}

/** The one button of a closed row: it opens a place, a dialog or the row. */
export interface RowAction {
  label: string;
  href?: string;
  run?: 'limits' | 'failures' | 'causes';
}

/** What this person may do from Home. */
export interface RowRights {
  /** Set budgets. */
  budgets?: boolean;
  /** Set model prices. */
  prices?: boolean;
  /** Open the Pricing page, which names the models. */
  pricing?: boolean;
}

/** Models without a price, with the form of the first one open. */
export const MISSING_PRICES_HREF = '/console/spend/pricing?show=missing';

/** Fewer failed requests than one in a hundred are said, not pushed. */
export const FAILURE_SHARE = 0.01;

export const RANGE_WORDS: Record<BriefingRange, string> = {
  '24h': 'the last 24 hours',
  '7d': 'the last 7 days',
  '30d': 'the last 30 days',
  '1y': 'the last year',
  today: 'today so far (UTC)',
  'this-month': 'this month so far (UTC)',
};

export const RANGE_LABEL: Record<BriefingRange, string> = {
  '24h': '24h',
  '7d': '7d',
  '30d': '30d',
  '1y': '1y',
  today: 'today',
  'this-month': 'this month',
};

/** A calendar period, counted in UTC like budgets, not a rolling window. */
export function calendarRange(range: BriefingRange): boolean {
  return range === 'today' || range === 'this-month';
}

/** The words of one choice in a period menu. */
export function rangeOption(range: BriefingRange): string {
  return calendarRange(range) ? sentenceCase(RANGE_LABEL[range]) : range;
}

/** "in 30d", but "this month": a calendar period takes no preposition. */
export function inRange(range: BriefingRange): string {
  return (calendarRange(range) ? '' : 'in ') + RANGE_LABEL[range];
}

/** What the change is measured against. A part month never meets a whole one. */
export function priorWords(range: BriefingRange): string {
  if (range === 'today') return 'same part of yesterday';
  if (range === 'this-month') return 'same part of last month';
  return 'previous ' + RANGE_LABEL[range];
}

/** The nearest rolling range, for a list that has no calendar periods. */
export function rollingRange(range: BriefingRange): BriefingRange {
  return range === 'today' ? '24h' : range === 'this-month' ? '30d' : range;
}

export function sentenceCase(words: string): string {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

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
    return current === 0 ? `Same as the ${priorWords(range)}` : null;
  const change = Math.round(((current - prior) / prior) * 100);
  if (change === 0) return `Same as the ${priorWords(range)}`;
  return `${change > 0 ? '+' : '−'}${Math.abs(change)}% vs the ${priorWords(range)}`;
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

/** The account budget whose limit is spent, when there is one. */
export function spentBudget(details: UsageDetails): BudgetFact | null {
  return (
    (details.budgets ?? []).find(
      (b) =>
        !b.subject_id && b.hard != null && b.spend != null && b.spend >= b.hard
    ) ?? null
  );
}

export function usageText(
  data: BriefingSection<UsageDetails>,
  unit: UsageUnit,
  rights: RowRights = {}
): RowText {
  const text = usageWords(data, unit);
  const reached = spentBudget(data.details);
  if (reached)
    return {
      ...text,
      sentence: `The ${periodWord(reached.period).toLowerCase()} limit of ${formatUsd(reached.hard!)} is reached.`,
      action: rights.budgets
        ? { label: 'Raise limit', run: 'limits' }
        : undefined,
    };
  const unpriced = Number(data.coverage.unpriced ?? 0);
  if (unpriced && data.details.current?.requests)
    return {
      ...text,
      // Known tokens stay on show: they are what can be measured.
      sub:
        text.sub ??
        (unit === 'dollars' && data.details.current.tokens != null
          ? plural(data.details.current.tokens, 'token')
          : undefined),
      sentence: `${plural(unpriced, 'request')} ${unpriced === 1 ? 'has' : 'have'} no price, so spend reads low.`,
      action: rights.prices
        ? { label: 'Set prices', href: MISSING_PRICES_HREF }
        : rights.pricing
          ? { label: 'See models', href: MISSING_PRICES_HREF }
          : undefined,
    };
  return text;
}

function usageWords(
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
        : 'No metered usage ' + inRange(range) + '.',
    };
  }
  if (!current.requests)
    return {
      headline: 'No model traffic',
      sentence: `No model traffic ${calendarRange(range) ? '' : 'in '}${RANGE_WORDS[range]}.`,
    };
  if (unit === 'tokens')
    return {
      headline: tokensWords,
      sentence:
        dollars == null
          ? `${spend} ${inRange(range)}.`
          : `${spend}${limit != null ? ` of ${formatUsd(limit)}` : ''} ${inRange(range)}.`,
    };
  return {
    headline: spend,
    sub:
      limit != null && dollars != null ? `of ${formatUsd(limit)}` : undefined,
    sentence:
      tokens == null
        ? `Token counts unavailable ${inRange(range)}.`
        : `${tokensWords} used ${inRange(range)}.`,
  };
}

export const FAILED_STATES = new Set([
  'error',
  'failed',
  'failure',
  'denied',
  'blocked',
  'budget_denied',
  'upstream_error',
  'declined',
  'refused',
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
    failure: 'failed',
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

/** The state belongs to the event, even when its object was withheld. */
export function activityStatus(item: ActivityItem): string {
  if (item.kind === 'audit' && item.status === 'success') return 'succeeded';
  return statusWord(item.status);
}

// A missing actor may be a system event. Do not invent a person or turn
// a denied attempt into a successful change.
const AUDIT_ACTIONS: Record<string, [string, string]> = {
  'user.login': ['signed in', 'Sign-in'],
  'auth.login.succeeded': ['signed in', 'Sign-in'],
  'sso.login.succeeded': ['signed in with SSO', 'SSO sign-in'],
  'user.logout': ['signed out', 'Sign-out'],
  'auth.sessions.revoked': ['revoked sessions', 'Session revocation'],
  runtime_session_created: ['started a session', 'Session start'],
  runtime_session_updated: ['updated a session', 'Session update'],
  runtime_session_ended: ['ended a session', 'Session end'],
  stopped_key_refused: ['tried a stopped key', 'Refused key'],
  pull_request_opened: ['opened a pull request', 'Pull request'],
  session_content_search: ['searched session content', 'Session search'],
  artifact_search: ['searched artifacts', 'Artifact search'],
  artifact_read: ['read an artifact', 'Artifact read'],
  artifact_download: ['downloaded an artifact', 'Artifact download'],
  optimization_result_viewed: [
    'viewed an optimization result',
    'Optimization review',
  ],
  session_optimization_applied: [
    'applied a session optimization',
    'Session optimization',
  ],
  approval_created: ['requested approval', 'Approval request'],
  approval_escalated: ['escalated a request', 'Approval escalation'],
  permission_check: ['checked permissions', 'Permission check'],
  audit_chain_verified: ['verified the audit log', 'Audit check'],
  api_key_issued: ['issued an API key', 'API key creation'],
  role_assigned: ['assigned a role', 'Role assignment'],
  role_removed: ['removed a role', 'Role removal'],
  managed_agent_updated: ['updated an agent', 'Agent update'],
  managed_agent_removed: ['removed an agent', 'Agent removal'],
  management_change: ['changed settings', 'Settings change'],
  management_undo: ['undid a settings change', 'Settings reversal'],
  runner_session_start: ['started a runner session', 'Runner session start'],
  agent_session_start: ['started an agent session', 'Agent session start'],
  'agent.note_sent': ['sent a note', 'Note'],
  'agent.note_delivered': ['delivered a note', 'Note delivery'],
  flow_execution_stop_requested: [
    'asked to stop a run',
    'Request to stop a run',
  ],
};

const CONFIG_NAMES: Record<string, string> = {
  mcp_server: 'an MCP server',
  tool_configuration: 'a tool',
  tool_rule: 'a tool rule',
  approval_workflow: 'an approval route',
  tracker: 'a tracker',
  flow: 'a flow',
  policy: 'a policy',
  fleet_finding: 'a fleet finding',
};

/** Why the gateway refused a model request. Unknown stays unknown. */
function refusalText(reason: string | undefined): string {
  switch (reason) {
    case 'model_not_allowed':
      return 'Model not allowed';
    case 'limit_turns':
      return 'the run reached its turn limit';
    case 'limit_tokens':
      return 'the run reached its token limit';
    case 'limit_spend':
      return 'the run reached its spend limit';
    case 'limit_budget':
      return 'a budget was reached';
    case 'limit_hosted':
      return 'the allowance for built-in models was used';
    case 'limit_unpriced':
      return 'a budget needs a price for the model';
    default:
      return 'the reason was not recorded';
  }
}

/** Use only the server's scoped identities and projected object labels. */
function auditSentence(item: ActivityItem, actor: string): string {
  const subject = item.subject || 'audit';
  const object = item.object_name;
  const by = actor ? actor + ' · ' : '';
  const status = activityStatus(item);
  const failure = failed(item.status);
  switch (subject) {
    case 'policy_deny':
      return actor
        ? `A rule blocked ${actor} from calling ${object || 'a tool'}`
        : `A rule blocked ${object || 'a call'}`;
    case 'policy_allow':
      return actor
        ? `A rule allowed ${actor} to call ${object || 'a tool'}`
        : `A rule allowed ${object || 'a call'}`;
    case 'policy_require_approval':
      return `${by}A rule required approval for ${object || 'a call'}`;
    case 'model_gateway_request':
      return `${by}Model request${object ? ' for ' + object : ''} ${item.status === 'budget_denied' ? 'blocked: ' + refusalText(item.denied_by) : status || 'recorded'}`;
    case 'auth.login.failed':
    case 'sso.login.failed':
      return by + 'Sign-in failed';
    case 'authentication':
      return by + 'Authentication ' + (status || 'recorded');
    case 'approval_approved':
    case 'approval_denied': {
      const decision = subject === 'approval_approved' ? 'approved' : 'denied';
      if (actor) return `${actor} ${decision} ${object || 'a request'}`;
      return `${object ? 'Request for ' + object : 'Request'} ${decision}`;
    }
    case 'agent.note_scope_denied':
      return by + 'Note blocked by access rules';
    case 'agent.note_undeliverable':
      return by + 'Note could not be delivered';
    case 'approval_expired':
      return (
        by + (object ? `Approval for ${object} expired` : 'An approval expired')
      );
    case 'permission_check':
      if (item.status !== 'not_permitted') break;
      return by + 'Access was not allowed';
    case 'approval_notification_sent':
      return by + 'Approval notification ' + (status || 'recorded');
    case 'approval_tool_executed':
      return (
        by +
        (object ? `Approved call to ${object} ` : 'Approved call ') +
        (status || 'recorded')
      );
    case 'redaction_applied':
      return by + 'Redaction applied';
    case 'budget_limit_reached':
      return by + 'A budget limit was reached';
    case 'ai_approval':
    case 'ai_approval_evaluated':
      return by + 'AI approval review ' + (status || 'recorded');
    case 'configuration_change':
      if (failure) return by + 'Settings change ' + status;
      return `${actor ? actor + ' changed' : 'Changed'} ${CONFIG_NAMES[object ?? ''] || 'settings'}`;
    case 'access.revoked':
    case 'access.restored':
      return (
        by +
        (subject === 'access.revoked' ? 'Access revoked' : 'Access restored')
      );
  }
  const action = AUDIT_ACTIONS[subject];
  if (!action) return by + (failure ? 'Event ' + status : 'Event recorded');
  const [verb, noun] = action;
  if (failure) return `${by}${noun} ${status}`;
  if (subject === 'approval_created' && object)
    return actor
      ? `${actor} requested approval for ${object}`
      : `Approval requested for ${object}`;
  if (actor) return `${actor} ${verb}`;
  if (subject === 'runtime_session_ended') return 'A session ended';
  if (subject === 'runtime_session_created') return 'A session started';
  if (subject === 'runtime_session_updated') return 'A session was updated';
  return `${noun} ${status || 'recorded'}`;
}

/** One case sentence, e.g. "Support agent ran issue_search". */
export function activitySentence(item: ActivityItem): string {
  const actor = item.agent_name || item.actor_name || '';
  const who = actor ? actor + ' · ' : '';
  const state = activityStatus(item);
  switch (item.kind) {
    case 'tool': {
      const tool = item.subject || 'a tool';
      if (actor && (state === 'ran' || state === 'succeeded'))
        return `${actor} ran ${tool}`;
      if (actor && (state === 'denied' || state === 'blocked'))
        return (
          `${actor} ${actor === 'You' ? 'were' : 'was'} blocked from calling ${tool}` +
          (item.tool_set ? `: outside tool set ${item.tool_set}` : '')
        );
      return `${who}${item.subject || 'Tool call'}${state ? ' ' + state : ''}${
        item.tool_set ? `: outside tool set ${item.tool_set}` : ''
      }`;
    }
    case 'approval':
      return `${who}Approval for ${item.subject || 'a tool'}${state ? ' ' + state : ''}`;
    case 'run':
      return `${item.subject || 'Flow'} run ${state || 'started'}`;
    case 'session':
      return `${who}Session ${state || 'active'}`;
    case 'audit':
      return auditSentence(item, actor);
  }
}

export function activityText(
  data: BriefingSection<ActivityDetails, ActivityItem>
): RowText {
  const counts = data.details.counts;
  const range = inRange(data.range);
  const headline =
    (data.coverage.floor ? 'At least ' : '') +
    (data.unit === 'calls'
      ? plural(data.headline ?? 0, 'call')
      : plural(data.headline ?? 0, 'case'));
  const runs = counts?.failed_runs ?? 0;
  const parts = [
    ...(counts?.errors
      ? [
          `${plural(counts.errors, 'call')} failed or ${counts.errors === 1 ? 'was' : 'were'} refused`,
        ]
      : []),
    ...(runs ? [`${plural(runs, 'run')} failed`] : []),
  ];
  if (parts.length)
    return {
      headline,
      sentence: `${parts.join(' and ')} ${range}.`,
      action: { label: 'See failures', run: 'failures' },
    };
  if (!counts) {
    const failure = data.items.find((item) => failed(item.status));
    if (failure) return { headline, sentence: activitySentence(failure) + '.' };
  }
  // The list below the row reads the same events: say what it lists first.
  const refused = data.details.digest?.exceptions.find((item) =>
    failed(item.status)
  );
  if (refused)
    return {
      headline,
      sentence: activitySentence(refused) + '.',
      action: { label: 'See failures', run: 'failures' },
    };
  return {
    headline,
    sentence: data.items.length
      ? `Nothing failed or was refused ${range}.`
      : `Nothing happened ${range}.`,
  };
}

export const OUTPUT_WORDS: Record<string, [string, string]> = {
  pull_request: ['pull request', 'pull requests'],
  merge_request: ['merge request', 'merge requests'],
  review: ['review', 'reviews'],
  issue: ['issue', 'issues'],
  artifact: ['artifact', 'artifacts'],
  outcome: ['outcome', 'outcomes'],
  tool: ['tool call', 'tool calls'],
  session: ['session', 'sessions'],
  approval: ['approval', 'approvals'],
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
  if (data.headline == null && data.coverage.unavailable)
    return {
      headline: 'Unavailable',
      sentence: 'Review access to the delivery sources.',
    };
  if (!data.headline && d.revision != null)
    return {
      headline: '0 outputs',
      sentence: data.coverage.unavailable
        ? 'Some delivery sources are unavailable.'
        : d.revision === 0
          ? `No merges or closed issues ${inRange(data.range)}.`
          : `No matching deliveries ${inRange(data.range)}.`,
    };
  const headline = plural(data.headline ?? 0, 'output');
  const floor = data.coverage.floor ? 'At least ' : '';
  if (!data.headline)
    return { headline, sentence: `No outputs ${inRange(data.range)}.` };
  const pull = d.per_pull_request_usd;
  const review = d.per_review_usd;
  if (pull != null || review != null) {
    return {
      headline: floor ? floor + headline.toLowerCase() : headline,
      sentence:
        pull == null
          ? `Reviews cost ${formatUsd(review!)} est. each.`
          : `Pull requests cost ${formatUsd(pull)} est. each${review == null ? '.' : `, reviews ${formatUsd(review)}.`}`,
    };
  }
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
  'policy-blocks': ['rule block', 'rule blocks'],
};

export const CHECK_NAME: Record<string, string> = {
  'not-onboarded': 'agent onboarding',
  'outside-runner': 'required runners',
  'unapproved-extensions': 'extensions',
  'over-hard-budget': 'hard budgets',
  'over-soft-budget': 'soft budgets',
  redactions: 'redactions',
  'policy-blocks': 'rule blocks',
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
  if (item.value == null) {
    const name = CHECK_NAME[item.id] ?? 'Check';
    return `${name.charAt(0).toUpperCase()}${name.slice(1)}: ${COVERAGE_WORDS[item.state] ?? 'Unavailable'}`;
  }
  const prefix = item.state === 'partial' ? 'At least ' : '';
  return `${prefix}${formatCount(item.value)} ${item.value === 1 ? one : many}`;
}

/** The fix for one check, for the button that opens it. */
export const CHECK_FIX: Record<string, string> = {
  'not-onboarded': 'Onboard',
  'outside-runner': 'Open runners',
  'unapproved-extensions': 'Review extensions',
  'over-hard-budget': 'Raise limit',
  'over-soft-budget': 'Raise limit',
};

const CHECK_SENTENCE: Record<string, [string, string]> = {
  'not-onboarded': [
    'discovered agent is not onboarded',
    'discovered agents are not onboarded',
  ],
  'outside-runner': [
    'agent runs outside a required runner',
    'agents run outside a required runner',
  ],
  'unapproved-extensions': [
    'unapproved extension is loaded',
    'unapproved extensions are loaded',
  ],
  'over-hard-budget': [
    'agent is over its budget limit',
    'agents are over their budget limit',
  ],
  'over-soft-budget': [
    'agent is past its budget warning',
    'agents are past their budget warning',
  ],
  redactions: ['record was redacted', 'records were redacted'],
  'policy-blocks': [
    'call was blocked by a rule',
    'calls were blocked by a rule',
  ],
};

function allClear(checks: number): string {
  return checks === 1
    ? 'The 1 check is clear.'
    : `All ${plural(checks, 'check')} are clear.`;
}

export function complianceText(
  data: BriefingSection<ComplianceDetails, ComplianceItem>,
  fix: (item: ComplianceItem) => Omit<RowAction, 'label'> | null = () => null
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
    // What is wrong now comes before what the rules did in the period: a
    // block or a redaction is the rule working, and needs nobody.
    const first =
      findings.find((item) => CHECK_FIX[item.id] && item.scope === 'now') ??
      findings[0];
    const value = first.value ?? 0;
    const [one, many] = CHECK_SENTENCE[first.id] ?? [first.id, first.id];
    const target = CHECK_FIX[first.id] ? fix(first) : null;
    return {
      headline,
      sentence: `${first.state === 'partial' ? 'At least ' : ''}${formatCount(value)} ${value === 1 ? one : many}.`,
      action: target ? { label: CHECK_FIX[first.id], ...target } : undefined,
    };
  }
  if (partial)
    return { headline, sentence: 'Some checks could not be measured.' };
  return {
    headline,
    sentence: allClear(data.details.checked?.length ?? data.items.length),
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
  if (!model?.served && !tool?.served) return { headline, sentence };
  if (model?.failed) {
    const share = model.failed / Math.max(1, model.requests);
    return {
      headline,
      sentence: `${failureWords(model)}.`,
      action:
        model.failures?.some((group) => !group.over) && share >= FAILURE_SHARE
          ? { label: 'See cause', run: 'causes' }
          : undefined,
    };
  }
  if (tool?.failed)
    return {
      headline,
      sentence: `${sentence} ${plural(tool.failed, 'tool call')} failed.`,
    };
  return {
    headline,
    sentence: `${sentence} No ${model?.served ? 'requests' : 'calls'} failed.`,
  };
}

/** "6K requests failed, mostly 403 from Support agent", from the evidence. */
export function failureWords(plane: GatewayPlane): string {
  const text = `${plural(plane.failed, 'request')} failed`;
  const main = plane.failures?.[0];
  const count = main?.count ?? 0;
  if (!main || count * 2 <= plane.failed) return text;
  const caller = main.callers?.[0];
  const from =
    caller && caller.count * 2 > (main.sampled ?? 0)
      ? ` from ${caller.name}`
      : '';
  return `${text}, ${count === plane.failed ? (count === 1 ? 'with' : 'all') : 'mostly'} ${main.status_code ?? 'no status'}${from}`;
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
