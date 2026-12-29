/**
 * Addresses, ranges and words of the new console's agent page.
 *
 * The page has five tabs (Activity, Access, Rules, Cost, Extensions) and a
 * More menu that opens the agent's notes and device controls as panels.
 * Every tab value an older link may carry is translated here, once, at the
 * boundary, so old bookmarks and links from other pages keep landing on the
 * right content.
 */
import type { SessionState } from '../session-reader-api';
import type { AgentRangeWindow, AgentRecentCase } from '../agent-page-api';
import {
  approvedCallLabel,
  automaticApproval,
  DEFAULT_APPLIED_LABEL,
  LOCAL_PROMPT_LABELS,
} from './approvals';
import {
  agentCallTitle,
  isGeneratedSummary,
  summaryAmounts,
} from './call-title';
import { inboxToolLabel } from './tool-label';
import { visibleLine } from './visible-text';

export type AgentPageTab =
  'activity' | 'access' | 'rules' | 'cost' | 'extensions';

/** Panels opened from More: they keep today's tools in place. */
export type AgentPagePanel =
  'notes' | 'desktop' | 'ssh' | 'vnc' | 'dashboard' | 'associated-flows';

/** The classic tab whose body each new tab or panel shows. */
export type ClassicAgentTab =
  | 'sessions'
  | 'tools'
  | 'models'
  | 'credentials'
  | 'extensions'
  | AgentPagePanel;

export const AGENT_PAGE_TABS: ReadonlyArray<{
  id: AgentPageTab;
  label: string;
}> = [
  { id: 'activity', label: 'Activity' },
  { id: 'access', label: 'Access' },
  { id: 'rules', label: 'Rules' },
  { id: 'cost', label: 'Cost' },
  { id: 'extensions', label: 'Extensions' },
];

export const AGENT_PAGE_PANELS: readonly AgentPagePanel[] = [
  'notes',
  'desktop',
  'ssh',
  'vnc',
  'dashboard',
  'associated-flows',
];

const TAB_TO_CLASSIC: Record<AgentPageTab, ClassicAgentTab> = {
  activity: 'sessions',
  access: 'credentials',
  rules: 'tools',
  cost: 'models',
  extensions: 'extensions',
};

/**
 * Every tab value a link may carry, old or new, and where it lands. The
 * eleven classic values are `sessions`, `tools`, `models`, `vnc`, `desktop`,
 * `ssh`, `dashboard`, `associated-flows`, `notes`, `extensions` and
 * `credentials`.
 */
const ANY_TO_PAGE: Record<string, AgentPageTab | AgentPagePanel> = {
  activity: 'activity',
  sessions: 'activity',
  access: 'access',
  credentials: 'access',
  connections: 'access',
  rules: 'rules',
  tools: 'rules',
  cost: 'cost',
  models: 'cost',
  extensions: 'extensions',
  notes: 'notes',
  desktop: 'desktop',
  ssh: 'ssh',
  vnc: 'vnc',
  dashboard: 'dashboard',
  'associated-flows': 'associated-flows',
};

export interface AgentPagePlace {
  /** The tab that is marked, or null while a More panel is open. */
  tab: AgentPageTab | null;
  panel: AgentPagePanel | null;
  /** The value written back to `?tab=`. */
  value: AgentPageTab | AgentPagePanel;
  classic: ClassicAgentTab;
}

/** Translate any `?tab=` value; unknown or missing values open Activity. */
export function agentPagePlace(raw: string | null | undefined): AgentPagePlace {
  const value = (raw && ANY_TO_PAGE[raw]) || 'activity';
  if ((AGENT_PAGE_PANELS as readonly string[]).includes(value)) {
    const panel = value as AgentPagePanel;
    return { tab: null, panel, value: panel, classic: panel };
  }
  const tab = value as AgentPageTab;
  return { tab, panel: null, value: tab, classic: TAB_TO_CLASSIC[tab] };
}

export type AgentRangeKey = 'last-7' | 'last-30' | 'last-90' | 'custom';

export const AGENT_RANGES: ReadonlyArray<{
  value: AgentRangeKey;
  label: string;
}> = [
  { value: 'last-7', label: 'Last 7 days' },
  { value: 'last-30', label: 'Last 30 days' },
  { value: 'last-90', label: 'Last 90 days' },
  { value: 'custom', label: 'Custom range' },
];

const DAY = 24 * 60 * 60 * 1000;
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

export interface AgentRangeChoice {
  key: AgentRangeKey;
  /** Inclusive local days (YYYY-MM-DD) of a custom range. */
  from?: string;
  to?: string;
}

/** Read the range from the page address; anything unknown is Last 30 days. */
export function readAgentRange(search: string): AgentRangeChoice {
  const params = new URLSearchParams(search);
  const range = params.get('range');
  if (range === 'last-7' || range === 'last-30' || range === 'last-90')
    return { key: range };
  const from = params.get('from') ?? '';
  const to = params.get('to') ?? '';
  if (
    range === 'custom' &&
    ISO_DAY.test(from) &&
    ISO_DAY.test(to) &&
    from <= to
  )
    return { key: 'custom', from, to };
  return { key: 'last-30' };
}

/** The window the reads use, with a stable cache key. */
export function agentRangeWindow(
  choice: AgentRangeChoice,
  now: number = Date.now()
): AgentRangeWindow {
  if (choice.key === 'custom' && choice.from && choice.to) {
    const start = new Date(choice.from + 'T00:00:00');
    const end = new Date(choice.to + 'T00:00:00');
    end.setDate(end.getDate() + 1);
    return {
      key: 'custom:' + choice.from + ':' + choice.to,
      start: start.toISOString(),
      end: end.toISOString(),
    };
  }
  const days = Number(
    (choice.key === 'custom' ? 'last-30' : choice.key).slice(5)
  );
  // Rounded to the minute so repeated reads share one cache entry.
  const start = Math.floor((now - days * DAY) / 60000) * 60000;
  return { key: 'last-' + days, start: new Date(start).toISOString() };
}

/** The range label beside the facts ("Last 30 days", "1 Dec to 7 Dec"). */
export function agentRangeLabel(choice: AgentRangeChoice): string {
  if (choice.key === 'custom' && choice.from && choice.to)
    return choice.from + ' to ' + choice.to;
  return (
    AGENT_RANGES.find((range) => range.value === choice.key)?.label ??
    'Last 30 days'
  );
}

/** Sessions state filter of the Activity tab. Empty means all states. */
export type AgentSessionFilter = '' | SessionState;

export const AGENT_SESSION_FILTERS: ReadonlyArray<{
  value: AgentSessionFilter;
  label: string;
}> = [
  { value: '', label: 'All states' },
  { value: 'live', label: 'Live' },
  { value: 'idle', label: 'Idle' },
  { value: 'ended', label: 'Ended' },
];

/**
 * All sessions: the Sessions list with this agent, the page's range and the
 * Activity state filter. Only active filters travel.
 */
export function allSessionsHref(
  agentId: string,
  choice: AgentRangeChoice,
  status: AgentSessionFilter
): string {
  const params = new URLSearchParams({ agentId });
  if (choice.key === 'custom' && choice.from && choice.to) {
    params.set('from', choice.from);
    params.set('to', choice.to);
  } else {
    params.set('range', choice.key === 'custom' ? 'last-30' : choice.key);
  }
  if (status) params.set('status', status);
  return '/console/sessions?' + params;
}

export type CaseTone = 'ok' | 'warn' | 'bad' | '';

/** The decision word of a case and its chip tone. */
export function caseDecision(
  row: Pick<
    AgentRecentCase,
    | 'status'
    | 'did_not_run'
    | 'awaiting_poll'
    | 'local_prompt'
    | 'auto_approved_reason'
  >
): {
  label: string;
  tone: CaseTone;
} {
  const notRun = approvedCallLabel(row);
  if (notRun) return { label: notRun, tone: 'warn' };
  // The agent asked at its own prompt, so nothing was refused.
  if (row.local_prompt)
    return { label: LOCAL_PROMPT_LABELS[row.local_prompt], tone: '' };
  switch (row.status) {
    case 'approved':
      // Nobody looked at it, so it does not get the green of a decision.
      return row.auto_approved_reason
        ? {
            label:
              row.auto_approved_reason === 'question_default'
                ? DEFAULT_APPLIED_LABEL
                : 'Auto-approved',
            tone: '',
          }
        : { label: 'Approved', tone: 'ok' };
    case 'declined':
      return { label: 'Denied', tone: 'bad' };
    case 'pending':
      return { label: 'Held', tone: 'warn' };
    case 'expired':
      return { label: 'Not answered', tone: 'bad' };
    case 'cancelled':
      return { label: 'Cancelled', tone: '' };
    default:
      return { label: row.status || 'Unknown', tone: '' };
  }
}

/** The tool of a case by the name the Inbox gives it. */
function caseTool(row: AgentRecentCase): string {
  return inboxToolLabel({ tool: row.tool_name, server: row.server_name });
}

/**
 * What the agent asked to do, titled as in the Inbox: the agent's own words
 * and the command, else a written summary, else the tool. A summary the server
 * made only repeats the arguments, so it goes to the line below.
 */
export function caseSentence(row: AgentRecentCase, agentName: string): string {
  const said = agentCallTitle(agentName, caseTool(row), row.arguments);
  if (said) return said;
  const summary = row.summary?.replace(/\s+/g, ' ').trim();
  if (summary && !isGeneratedSummary(summary, row.tool_name))
    return /[.!?]$/.test(summary) ? summary : summary + '.';
  if (!summary) {
    const where = row.server_name ? ' on ' + row.server_name : '';
    return agentName + ' asked to run ' + row.tool_name + where + '.';
  }
  const amounts = summaryAmounts(summary, row.tool_name);
  return `${agentName} asked to run ${caseTool(row)}${amounts ? ` with ${amounts}` : ''}`;
}

/** The arguments a case's title leaves out, so like calls stay apart. */
export function caseDetail(row: AgentRecentCase, agentName: string): string {
  const summary = row.summary?.replace(/\s+/g, ' ').trim() ?? '';
  if (
    !isGeneratedSummary(summary, row.tool_name) ||
    agentCallTitle(agentName, caseTool(row), row.arguments)
  )
    return '';
  return visibleLine(
    summary
      .slice(`Allow ${row.tool_name}`.length)
      .replace(/^ with /, '')
      .replace(/\?$/, '')
  );
}

/** Who decided a case, for its meta line. */
export function caseApprover(row: AgentRecentCase): string {
  if (row.status === 'pending') return 'Waiting for an approver';
  if (row.approver) return row.approver;
  if (row.approver_hidden) return 'An approver';
  if (row.status === 'approved' && row.auto_approved_reason)
    return automaticApproval(row.auto_approved_reason);
  if (row.decided_by_ai && row.status === 'approved')
    return 'Approved by the AI approver';
  if (row.decided_by_ai && row.status === 'declined')
    return 'Denied by the AI approver';
  if (row.decided_by_rule) return 'Decided by a rule';
  return '';
}
