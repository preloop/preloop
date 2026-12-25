/**
 * The new console's flow page: tabs, the header sentence, neighbours and the
 * result filter of recent cases. Pure helpers, so the page and its tests
 * read the same rules. `flow-view.ts` renders them behind the per-person
 * switch; with the switch off the page is the one it was.
 */
import { runsOnThisInstallation } from '../../utils/run-location';
import { randomUuid } from '../../utils/random-uuid';
import { consoleHref } from '../../console-route-aliases';
import type { ConsoleReadCache } from '../../console-read-cache';
import type { RunWindow } from './run-window';
import type { Flow } from '../../types';
import { flowRuntimeLabel } from '../../utils/flow-runtime';

export const FLOW_TABS = [
  { id: 'activity', label: 'Activity' },
  { id: 'setup', label: 'Setup' },
  { id: 'access', label: 'Access' },
  { id: 'cost', label: 'Cost' },
] as const;

export type FlowTab = (typeof FLOW_TABS)[number]['id'];

/** The tab named by `?tab=`, Activity otherwise. */
export function flowTabFromSearch(search: string): FlowTab {
  const tab = new URLSearchParams(search).get('tab');
  return FLOW_TABS.some((t) => t.id === tab) ? (tab as FlowTab) : 'activity';
}

/** The same location with `?tab=` set; Activity drops the parameter. */
export function flowTabHref(
  pathname: string,
  search: string,
  tab: FlowTab
): string {
  const params = new URLSearchParams(search);
  if (tab === 'activity') params.delete('tab');
  else params.set('tab', tab);
  const query = params.toString();
  return `${pathname}${query ? `?${query}` : ''}`;
}

export type FlowState = 'Enabled' | 'Paused' | 'Retired';

export function flowState(flow: Pick<Flow, 'is_enabled' | 'retired_at'>) {
  if (flow.retired_at) return 'Retired' as const;
  return flow.is_enabled ? ('Enabled' as const) : ('Paused' as const);
}

/** Chip colour by state: green when it starts work, neutral otherwise. */
export function flowStateVariant(state: FlowState): 'success' | 'neutral' {
  return state === 'Enabled' ? 'success' : 'neutral';
}

/**
 * "a hosted runner", "the runner pool build-linux", "a persistent agent". On a
 * self-hosted server nothing is hosted, so it says "this installation".
 * A flow pinned to one runner stores that runner's id, which nobody can read:
 * `runner` is its name when the page could look it up.
 */
export function runnerPhrase(flow: Flow, runner?: string): string {
  const config = (flow.agent_config ?? {}) as Record<string, unknown>;
  if (config.execution_path === 'persistent') return 'a persistent agent';
  if (isUuid(flow.runner_pool))
    return runner ? `the runner ${runner}` : 'a private runner';
  const pool = (flow.runner_pool ?? '').trim();
  if (pool.toLowerCase() === 'auto')
    return runsOnThisInstallation()
      ? 'any private runner, or this installation'
      : 'any private runner, or a hosted one';
  if (pool && pool.toLowerCase() !== 'server') return `the runner pool ${pool}`;
  return runsOnThisInstallation() ? 'this installation' : 'a hosted runner';
}

/**
 * One sentence under the title naming the trigger and the runner:
 * "Pull request opened. Codex runs on a hosted runner."
 */
export function flowHeaderSentence(
  flow: Flow,
  triggerLabel: string,
  runner?: string
): string {
  const trigger = triggerLabel.trim().replace(/\.$/, '');
  const runtime = flowRuntimeLabel(flow.agent_type);
  const runs = `${runtime} runs on ${runnerPhrase(flow, runner)}.`;
  return trigger ? `${trigger}. ${runs}` : runs;
}

/** The same runner as a link: "Hosted runner", "Runner pool build-linux". */
function runnerLabel(phrase: string): string {
  const words = phrase.replace(/^(a|the) /, '');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export interface FlowNeighbour {
  kind: 'tracker' | 'agent' | 'model' | 'runner' | 'rules' | 'proposals';
  label: string;
  href: string;
  icon: string;
}

export function isUuid(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(
      value
    )
  );
}

/**
 * Objects this flow depends on, each a link to its page, in the order the
 * spec gives: tracker, agent, model, runner, rules, proposals. Only what the
 * flow names is listed; names come from the reads the page already made.
 */
export function flowNeighbours(
  flow: Flow,
  names: {
    tracker?: string;
    agent?: string;
    model?: string;
    runner?: string;
  } = {}
): FlowNeighbour[] {
  const out: FlowNeighbour[] = [];
  const trackerId = isUuid(flow.trigger_event_source)
    ? flow.trigger_event_source
    : (flow.git_clone_config?.repositories ?? []).find((r) => r.tracker_id)
        ?.tracker_id;
  if (trackerId)
    out.push({
      kind: 'tracker',
      label: names.tracker || 'Tracker',
      href: consoleHref(`/console/trackers/${encodeURIComponent(trackerId)}`),
      icon: 'git',
    });
  const config = (flow.agent_config ?? {}) as Record<string, unknown>;
  if (typeof config.target_agent_id === 'string' && config.target_agent_id)
    out.push({
      kind: 'agent',
      label: names.agent || 'Agent',
      href: consoleHref(
        `/console/agents/${encodeURIComponent(config.target_agent_id)}`
      ),
      icon: 'robot',
    });
  if (flow.ai_model_id)
    out.push({
      kind: 'model',
      label: names.model || flow.ai_model_name || 'Model',
      href: consoleHref(
        `/console/models/${encodeURIComponent(flow.ai_model_id)}`
      ),
      icon: 'cpu',
    });
  out.push({
    kind: 'runner',
    label: runnerLabel(runnerPhrase(flow, names.runner)),
    href: consoleHref('/console/runners'),
    icon: 'hdd-stack',
  });
  out.push({
    kind: 'rules',
    label: 'Rules',
    href: consoleHref('/console/rules'),
    icon: 'shield',
  });
  out.push({
    kind: 'proposals',
    label: 'Proposals',
    href: consoleHref(
      `/console/flows/proposals?flow_id=${encodeURIComponent(flow.id ?? '')}`
    ),
    icon: 'list-ul',
  });
  return out;
}

/** Result filters of Recent cases, as server status filters. */
export const CASE_FILTERS = [
  { id: 'all', label: 'All', statuses: [] as string[] },
  {
    id: 'failed',
    label: 'Failed',
    statuses: ['FAILED', 'TIMEOUT', 'TIMED_OUT', 'ERROR'],
  },
  { id: 'succeeded', label: 'Succeeded', statuses: ['SUCCEEDED'] },
  {
    id: 'running',
    label: 'Running',
    statuses: [
      'PENDING',
      'STARTING',
      'INITIALIZING',
      'RUNNING',
      'RESUMING',
      'WAITING_FOR_HUMAN',
    ],
  },
] as const;

export type CaseFilter = (typeof CASE_FILTERS)[number]['id'];

export const CASES_PAGE_SIZE = 50;

/** "1–25 of 1,412", "No cases", never a guessed total. */
export function casesRangeText(
  page: number,
  rows: number,
  total: number | null
): string {
  if (!rows) return 'No cases';
  const start = page * CASES_PAGE_SIZE + 1;
  const end = start + rows - 1;
  const fmt = (n: number) => n.toLocaleString('en-US');
  return total === null
    ? `${fmt(start)}–${fmt(end)}`
    : `${fmt(start)}–${fmt(end)} of ${fmt(total)}`;
}

/** Which read failed: the flow is outside the caller's access, or not read. */
export function flowLoadProblem(error: unknown): 'no-access' | 'error' {
  const status = (error as { status?: number } | null)?.status;
  return status === 403 || status === 404 ? 'no-access' : 'error';
}

/** The URL uses one-based pages. Bound offsets to a signed database integer. */
export function caseLocation(search: string): {
  filter: CaseFilter;
  page: number;
} {
  const params = new URLSearchParams(search);
  const filter =
    CASE_FILTERS.find((row) => row.id === params.get('state'))?.id ?? 'all';
  const raw = params.get('page') ?? '';
  const page = /^[1-9]\d{0,7}$/.test(raw) ? Number(raw) - 1 : 0;
  return { filter, page: page * CASES_PAGE_SIZE <= 2147483647 ? page : 0 };
}

export interface CasePlace {
  flow: string;
  filter: CaseFilter;
  page: number;
  id: string;
  scroll: number;
  top: number;
  rows: RunWindow;
}

// History gets an opaque reference only. The same flow can have more than
// one visit, and the measurements and focus belong to that visit's identity.
const places = new WeakMap<ConsoleReadCache, Map<string, CasePlace>>();

export function rememberCase(cache: ConsoleReadCache, place: CasePlace): void {
  const visits = places.get(cache) ?? new Map<string, CasePlace>();
  const key = randomUuid();
  history.replaceState({ ...history.state, flowCasePlace: key }, '');
  visits.set(key, place);
  if (visits.size > 8) visits.delete(visits.keys().next().value!);
  places.set(cache, visits);
}

export function casePlace(
  cache: ConsoleReadCache | undefined,
  flow: string,
  filter: CaseFilter,
  page: number
): CasePlace | undefined {
  const place = cache && places.get(cache)?.get(history.state?.flowCasePlace);
  return place &&
    place.flow === flow &&
    place.filter === filter &&
    place.page === page
    ? place
    : undefined;
}
