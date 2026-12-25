/**
 * Outcomes and plan reads for Start, Home and the Rollout plan.
 *
 * One scoped plan read (`GET /console/plan`) is shared by every Home
 * variant and the plan page through the frame's read cache. Every step is
 * derived on the server from live evidence; nothing here marks a step done.
 */
import { signInError } from './utils/mcp-sign-in';
import { ApiError, fetchWithAuth } from './api';
import { REST_API_PREFIX } from './api-path';
import { INBOX_CHANGED_EVENT, refreshInboxCount } from './console-inbox-item';
import type { ConsoleReadCache } from './console-read-cache';

const base = REST_API_PREFIX + '/console';

export type OutcomeChoice =
  'approve' | 'review' | 'govern' | 'automate' | 'team';
export type Landing = 'start' | 'member' | 'briefing';
export type StepState =
  'done' | 'waiting' | 'needs_you' | 'todo' | 'unknown' | 'skipped';

export interface ConsoleOutcomes {
  revision: string;
  choices: {
    choice: OutcomeChoice;
    chosen_at: string;
    chosen_by_you: boolean;
  }[];
  can_edit: boolean;
  landing: Landing;
  welcome_dismissed: boolean;
  legacy_intent: string | null;
  plan: boolean;
}

export interface PlanStep {
  key: string;
  state: StepState;
  evidence: string;
  href: string | null;
  facts: Record<string, unknown>;
  revision?: number;
  owner?: { id: string; name: string | null } | null;
  invitation?: {
    id: string;
    email: string;
    status: string;
    expires_at: string;
  } | null;
  skipped?: { reason: string; by: string | null; at: string | null } | null;
  /** The step's place in the plan, 1 to 6, from the server. */
  number?: number;
  /** Counts for nothing in this selection; decided on the server. */
  optional?: boolean;
  /** The owner is no longer an active member; their name is not sent. */
  owner_left?: boolean;
  /** Nobody holds the step (its giver left before it came back). */
  unowned?: boolean;
  /** How the step reached its owner: the last hand-off or hand-back. */
  assigned?: {
    by: string | null;
    by_you: boolean;
    to_you: boolean;
    at: string | null;
    back: boolean;
    reason: string | null;
  } | null;
  /** The caller owns a step another member gave them and may return it. */
  can_hand_back?: boolean;
}

/** One chosen outcome's progress, carried by its row in a plan without the team. */
export interface RailFacts {
  outcome: Exclude<OutcomeChoice, 'team'>;
  verified: number;
  total: number;
  next: string | null;
}

export interface Progress {
  verified: number;
  skipped: number;
  total: number;
}

export interface TargetOption {
  id: string;
  name: string;
}

export interface TargetPage {
  items: TargetOption[];
  total: number;
}

export interface OutcomeRail {
  target?:
    | (Partial<TargetOption> & {
        key: string;
        label: string;
        revision: string;
        /** The only readable candidate, named without a saved choice. */
        only?: boolean;
      })
    | null;
  outcome: Exclude<OutcomeChoice, 'team'>;
  steps: PlanStep[];
  progress: Progress;
}

export interface TeamPlan {
  steps: PlanStep[];
  progress: Progress;
  next: { key: string; owner: PlanStep['owner'] } | null;
  rails: OutcomeChoice[];
}

export interface PersonalSample {
  tool_name: string;
  server_name: string;
  outcome: import('./components/effective-access-preview').PreviewOutcome;
  identity: string | null;
  rule: string | null;
  workflow: string | null;
}

export interface PersonalPlan {
  steps: PlanStep[];
  progress: Progress;
  provider_offset?: number;
  role?: { label: string; owner: boolean; extra: string[]; enforced: boolean };
  sets?: string[];
  samples?: PersonalSample[] | null;
  first_call?: { href: string; status: string } | null;
}

export interface ConsolePlan {
  outcomes: OutcomeChoice[];
  can_edit: boolean;
  kind: 'none' | 'rail' | 'team' | 'personal';
  rails: OutcomeRail[];
  team: TeamPlan | null;
  personal: PersonalPlan | null;
}

export interface PlanPerson {
  role?: string;
  id: string;
  name: string | null;
  email: string;
  /** Holds the permission the step's work needs. Absent means unknown. */
  eligible?: boolean;
}

/** What Start shows before anything is chosen. Derived; nothing is saved. */
export interface PlanPreview {
  team: { steps: PlanStep[]; progress: Progress };
  rails: { outcome: Exclude<OutcomeChoice, 'team'>; progress: Progress }[];
}

/** Start never waits for the preview: it gives up after this long. */
export const PREVIEW_GIVE_UP_MS = 5000;

export function fetchPlanPreview(signal?: AbortSignal): Promise<PlanPreview> {
  return call('/plan/preview', { signal });
}

/** Paint the cached preview at once and refresh it, like the plan read. */
export function readPlanPreview(
  cache: ConsoleReadCache | undefined,
  signal?: AbortSignal
): { hit?: PlanPreview; refresh: Promise<PlanPreview> } {
  if (!cache || cache.disposed) return { refresh: fetchPlanPreview(signal) };
  const { hit, refresh } = cache.read<PlanPreview>(
    { resource: 'console.plan.preview' },
    (inner) => fetchPlanPreview(inner),
    signal
  );
  return { hit: hit?.value, refresh };
}

/** Fired after any outcome or step change so every Home view rereads. */
export const PLAN_CHANGED_EVENT = 'console-plan-changed';

async function call<T>(
  path: string,
  init: RequestInit & { signal?: AbortSignal } = {}
): Promise<T> {
  const response = await fetchWithAuth(base + path, {
    cache: 'no-store',
    ...init,
    headers: init.body
      ? { 'Content-Type': 'application/json', ...(init.headers ?? {}) }
      : init.headers,
  });
  if (!response.ok) {
    let detail: unknown;
    try {
      detail = (await response.json())?.detail;
    } catch {
      detail = undefined;
    }
    const message =
      typeof detail === 'string'
        ? detail
        : typeof (detail as { message?: string })?.message === 'string'
          ? (detail as { message: string }).message
          : 'Request failed.';
    throw new ApiError(message, response.status);
  }
  return (await response.json()) as T;
}

export function fetchOutcomes(signal?: AbortSignal): Promise<ConsoleOutcomes> {
  return call('/outcomes', { signal });
}

/** Add choices. A union on the server: nothing chosen earlier is dropped. */
export function mergeOutcomes(
  choices: OutcomeChoice[],
  revision?: string,
  signal?: AbortSignal
): Promise<ConsoleOutcomes> {
  return call('/outcomes', {
    method: 'PUT',
    body: JSON.stringify({ choices, revision }),
    signal,
  });
}

/**
 * Stop tracking one outcome. Conditional on the selection revision; 409
 * means another editor changed the choices. Nothing set up changes.
 */
export function stopTracking(
  choice: OutcomeChoice,
  revision: string,
  signal?: AbortSignal
): Promise<ConsoleOutcomes> {
  const params = new URLSearchParams({ revision });
  return call(`/outcomes/${encodeURIComponent(choice)}?${params}`, {
    method: 'DELETE',
    signal,
  });
}

/** Search only the resources the current editor may use. */
export function findTargets(
  outcome: OutcomeRail['outcome'],
  q: string,
  offset: number,
  signal: AbortSignal
): Promise<TargetPage> {
  const params = new URLSearchParams({ q, offset: String(offset) });
  return call(`/plan/targets/${outcome}?${params}`, { signal });
}

/** Change only this choice and require the selection revision shown on Home. */
export function saveTarget(
  rail: OutcomeRail,
  id: string,
  signal: AbortSignal
): Promise<ConsoleOutcomes> {
  const target = rail.target;
  if (!target) throw new Error('You cannot change this selection.');
  return call('/outcomes', {
    method: 'PUT',
    body: JSON.stringify({
      choices: [rail.outcome],
      revision: target.revision,
      targets: { [rail.outcome]: { [target.key]: id } },
    }),
    signal,
  });
}

/** "Look around first" for this membership only. */
export function dismissStart(signal?: AbortSignal): Promise<ConsoleOutcomes> {
  return call('/outcomes/dismiss', { method: 'POST', signal });
}

export async function fetchPlan(
  signal?: AbortSignal,
  offset = 0
): Promise<ConsolePlan> {
  const plan = await call<ConsolePlan>(
    offset ? '/plan?provider_offset=' + offset : '/plan',
    { signal }
  );
  for (const step of plan.personal?.steps ?? []) {
    if (!step.key.startsWith('sign_in:')) continue;
    const facts = step.facts;
    if ('member_sign_in_error' in facts)
      facts.member_sign_in_error = signInError(
        facts.member_connection_state,
        facts.member_sign_in_error
      );
  }
  return plan;
}

/** Paint the cached plan at once and refresh it in the background. */
export function readPlan(
  cache: ConsoleReadCache | undefined,
  signal?: AbortSignal,
  offset = 0
): { hit?: ConsolePlan; refresh: Promise<ConsolePlan> } {
  if (!cache || cache.disposed) return { refresh: fetchPlan(signal, offset) };
  const { hit, refresh } = cache.read<ConsolePlan>(
    { resource: 'console.plan', ...(offset ? { filters: { offset } } : {}) },
    (inner) => fetchPlan(inner, offset),
    signal
  );
  return { hit: hit?.value, refresh };
}

export type StepChange =
  | { action: 'hand_off'; revision: number; owner_id: string }
  | { action: 'hand_off'; revision: number; invitation_id: string }
  | { action: 'skip'; revision: number; reason: string }
  | { action: 'restore'; revision: number }
  | { action: 'hand_back'; revision: number; reason: string };

/** One conditional change. 409 means another editor changed the step. */
export function changeStep(
  key: string,
  change: StepChange,
  signal?: AbortSignal
): Promise<ConsolePlan> {
  return call(`/plan/steps/${encodeURIComponent(key)}`, {
    method: 'PATCH',
    body: JSON.stringify(change),
    signal,
  });
}

export function findPeople(
  step: string,
  query: string,
  offset = 0,
  signal?: AbortSignal
): Promise<{ people: PlanPerson[]; next_offset: number | null }> {
  const params = new URLSearchParams({
    step,
    q: query,
    offset: String(offset),
  });
  return call(`/plan/people?${params}`, { signal });
}

/** Tell every mounted Home, plan and Inbox view to reread. */
export function announcePlanChange(cache?: ConsoleReadCache): void {
  if (cache?.disposed) return;
  cache?.invalidate(
    'console.plan',
    'console.plan.preview',
    'console.inbox',
    'console.inbox.count',
    'console.home.inbox'
  );
  if (cache) {
    window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
    void refreshInboxCount();
  }
  window.dispatchEvent(new CustomEvent(PLAN_CHANGED_EVENT));
}
