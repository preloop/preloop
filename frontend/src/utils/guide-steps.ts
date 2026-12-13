/**
 * The Overview's Next steps catalogue: what to fix, what to set up and what
 * to do next, decided from data the page already reads.
 *
 * Pure: no Lit, no fetch. The view builds {@link GuideInputs}, this module
 * decides which steps apply, which are done and in what order, and the
 * `<next-steps-card>` draws them.
 */
import {
  canResumeSetup,
  needsAgentSetup,
  setupUrl,
  type SetupAgent,
} from './agent-setup';
import { hasPermission, type UserPermissions } from '../permissions';
import {
  agentsOverBudget,
  type BudgetPolicyLike,
  type CheckValue,
} from './overview-compliance';

export type GuideIntent = 'govern' | 'flows' | 'explore';
export type GuideStepKind = 'fix' | 'setup' | 'grow';
export type GuideAction = 'open-budget-limits' | 'open-invite';
export type GuideTarget = { href: string } | { action: GuideAction };

export interface ExternalRecommendation {
  title: string;
  reason: string;
  href: string;
}

export interface GuideInputs {
  /** The declared intent; the server's `null` maps to `'govern'`. */
  intent: GuideIntent;
  permissions: UserPermissions;
  managedAgents: SetupAgent[];
  totalAgentsCount: number;
  hasFlows: boolean;
  budgetPolicies: BudgetPolicyLike[];
  hasToolPolicy: boolean;
  hasToolApproval: boolean;
  /**
   * The account added an MCP server of its own. Optional so a caller that
   * does not know (an older server, a failed list) never shows the step.
   */
  hasMcpServer?: boolean;
  userManagementEnabled: boolean;
  enabledUsersCount: number;
  discoveredNotOnboarded: CheckValue | undefined;
  unapprovedExtensions: CheckValue | undefined;
  outsideRequiredRunner: CheckValue | undefined;
  flowExecutions: { flow_id: string; status: string; start_time: string }[];
  deliveryReportEnabled: boolean | null;
  /** Always null in v1: no provider fills the slot yet. */
  recommendation: ExternalRecommendation | null;
}

export interface GuideStepDef {
  id: string;
  kind: GuideStepKind;
  intents: readonly GuideIntent[];
  permission: string | null;
  /** Whether the step applies at all. */
  precondition(i: GuideInputs): boolean;
  done(i: GuideInputs): boolean;
  label(i: GuideInputs): string;
  /** One plain consequence, at most 60 characters. */
  reason(i: GuideInputs): string;
  /** A skip lapses when this changes. */
  fingerprint(i: GuideInputs): string;
  target(i: GuideInputs): GuideTarget;
}

export interface ResolvedStep {
  id: string;
  kind: GuideStepKind;
  label: string;
  reason: string;
  done: boolean;
  skipped: boolean;
  fingerprint: string;
  target: GuideTarget;
}

/** How many steps the collapsed card shows. */
export const COLLAPSED_STEP_LIMIT = 3;
export const RECOMMENDATION_STEP_ID = 'grow-recommendation';

const ALL: readonly GuideIntent[] = ['govern', 'flows', 'explore'];
const KIND_ORDER: Record<GuideStepKind, number> = { fix: 0, setup: 1, grow: 2 };

/** A measured count; null, 'unavailable' and undefined all are not. */
function readable(value: CheckValue | undefined): value is number {
  return typeof value === 'number';
}

/**
 * A short, stable digest (FNV-1a, 32 bits, base 36). Fingerprints must fit
 * the server's 128 characters; a list of flow ids does not.
 */
function shortHash(text: string): string {
  let hash = 0x811c9dc5;
  for (let n = 0; n < text.length; n += 1) {
    hash ^= text.charCodeAt(n);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash.toString(36);
}

function count(value: CheckValue | undefined): number {
  return readable(value) ? value : 0;
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function connected(i: GuideInputs): number {
  return i.managedAgents.filter((a) => !needsAgentSetup(a)).length;
}

function incomplete(i: GuideInputs): number {
  return i.managedAgents.filter(canResumeSetup).length;
}

function overBudget(i: GuideInputs): number {
  const { soft, hard } = agentsOverBudget(i.budgetPolicies);
  return soft + hard;
}

/**
 * Flows whose three newest executions in the loaded page all failed, sorted
 * by id. A flow with fewer than three runs in the page is not counted.
 */
export function failingFlowIds(i: GuideInputs): string[] {
  const byFlow = new Map<string, { status: string; start_time: string }[]>();
  for (const run of i.flowExecutions) {
    const runs = byFlow.get(run.flow_id) ?? [];
    runs.push(run);
    byFlow.set(run.flow_id, runs);
  }
  const failing: string[] = [];
  for (const [flowId, runs] of byFlow) {
    const newest = [...runs]
      .sort((a, b) => Date.parse(b.start_time) - Date.parse(a.start_time))
      .slice(0, 3);
    if (newest.length === 3 && newest.every((r) => r.status === 'FAILED')) {
      failing.push(flowId);
    }
  }
  return failing.sort();
}

/** Today's "Onboard an agent" rule: registered is not onboarded. */
function agentOnboarded(i: GuideInputs): boolean {
  return i.managedAgents.length ? connected(i) > 0 : i.totalAgentsCount > 0;
}

export const GUIDE_STEPS: readonly GuideStepDef[] = [
  {
    id: 'fix-discovered',
    kind: 'fix',
    intents: ALL,
    permission: 'manage_agents',
    precondition: (i) => count(i.discoveredNotOnboarded) > 0,
    done: (i) => count(i.discoveredNotOnboarded) === 0,
    label: (i) =>
      `Onboard ${plural(count(i.discoveredNotOnboarded), 'discovered agent', 'discovered agents')}`,
    reason: () => 'They run outside your policies today.',
    fingerprint: (i) => String(count(i.discoveredNotOnboarded)),
    target: () => ({ href: '/console/agents#not-yet-governed' }),
  },
  {
    id: 'fix-runner',
    kind: 'fix',
    intents: ALL,
    permission: null,
    precondition: (i) => count(i.outsideRequiredRunner) > 0,
    done: (i) => count(i.outsideRequiredRunner) === 0,
    label: (i) =>
      `Move ${plural(count(i.outsideRequiredRunner), 'agent', 'agents')} into a required runner`,
    reason: () => 'Policy requires a runner for these agents.',
    fingerprint: (i) => String(count(i.outsideRequiredRunner)),
    target: () => ({ href: '/console/settings/runners' }),
  },
  {
    id: 'fix-extensions',
    kind: 'fix',
    intents: ALL,
    permission: null,
    precondition: (i) => count(i.unapprovedExtensions) > 0,
    done: (i) => count(i.unapprovedExtensions) === 0,
    label: (i) =>
      `Review ${plural(count(i.unapprovedExtensions), 'unapproved extension', 'unapproved extensions')}`,
    reason: () => 'They are loaded without a decision.',
    fingerprint: (i) => String(count(i.unapprovedExtensions)),
    target: () => ({ href: '/console/settings/compliance' }),
  },
  {
    id: 'fix-budget',
    kind: 'fix',
    intents: ALL,
    permission: 'manage_budgets',
    precondition: (i) => overBudget(i) > 0,
    done: (i) => overBudget(i) === 0,
    label: (i) => `${plural(overBudget(i), 'agent', 'agents')} over budget`,
    reason: () => 'Hard limits block; soft limits only warn.',
    fingerprint: (i) => String(overBudget(i)),
    target: () => ({ action: 'open-budget-limits' }),
  },
  {
    id: 'fix-not-connected',
    kind: 'fix',
    intents: ALL,
    permission: 'manage_agents',
    precondition: (i) => incomplete(i) > 0,
    done: (i) => incomplete(i) === 0,
    label: (i) =>
      `Resume setup for ${plural(incomplete(i), 'agent', 'agents')}`,
    reason: () => 'Check configuration and verify the connection.',
    fingerprint: (i) =>
      shortHash(
        i.managedAgents
          .filter(canResumeSetup)
          .map((a) => a.id ?? '?')
          .sort()
          .join(',')
      ),
    target: (i) => {
      const agents = i.managedAgents.filter(canResumeSetup);
      return {
        href:
          agents.length === 1 && agents[0].id
            ? setupUrl(agents[0].id)
            : '/console/agents',
      };
    },
  },
  {
    id: 'fix-flow-failing',
    kind: 'fix',
    intents: ALL,
    permission: 'view_flows',
    precondition: (i) => i.hasFlows && failingFlowIds(i).length > 0,
    done: (i) => failingFlowIds(i).length === 0,
    label: (i) => {
      const n = failingFlowIds(i).length;
      return `${plural(n, 'flow', 'flows')} failed ${n === 1 ? 'its' : 'their'} last 3 runs`;
    },
    reason: () => 'Review it before the next run.',
    fingerprint: (i) => {
      const ids = failingFlowIds(i);
      return `${ids.length}:${shortHash(ids.join(','))}`;
    },
    target: (i) => {
      const ids = failingFlowIds(i);
      return {
        href:
          ids.length === 1
            ? `/console/flows/${encodeURIComponent(ids[0])}`
            : '/console/flows',
      };
    },
  },
  {
    id: 'setup-agent',
    kind: 'setup',
    intents: ['govern', 'explore'],
    permission: 'manage_agents',
    precondition: () => true,
    done: agentOnboarded,
    label: () => 'Onboard an agent',
    reason: () => 'Nothing is governed until an agent connects.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/agents' }),
  },
  {
    id: 'setup-tool',
    kind: 'setup',
    intents: ['govern', 'explore'],
    permission: 'manage_tools',
    // Rules govern the tools an agent calls; with no server added there is
    // nothing of the user's own to write a rule for yet.
    precondition: (i) => i.hasMcpServer !== undefined,
    done: (i) => i.hasMcpServer === true,
    label: () => 'Connect a tool',
    reason: () => 'Add an MCP server, such as Stripe, to govern it.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/tools?add_server=1' }),
  },
  {
    id: 'setup-flow',
    kind: 'setup',
    intents: ['flows', 'explore'],
    permission: 'create_flows',
    precondition: () => true,
    done: (i) => i.hasFlows,
    label: () => 'Create a flow',
    reason: () => 'Runs on an event or a schedule.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/flows' }),
  },
  {
    id: 'setup-budget',
    kind: 'setup',
    intents: ALL,
    permission: 'manage_budgets',
    precondition: () => true,
    done: (i) => i.budgetPolicies.length > 0,
    label: () => 'Set a spending limit',
    reason: () => 'A runaway agent stops at the cap.',
    fingerprint: () => '1',
    target: () => ({ action: 'open-budget-limits' }),
  },
  {
    id: 'setup-tool-policy',
    kind: 'setup',
    intents: ALL,
    permission: 'manage_tools',
    precondition: () => true,
    done: (i) => i.hasToolPolicy,
    label: () => 'Write a rule for a tool',
    reason: () => 'Block or gate a tool you do not want used freely.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/policies' }),
  },
  {
    id: 'grow-tool-approval',
    kind: 'grow',
    intents: ALL,
    permission: 'manage_tools',
    precondition: () => true,
    done: (i) => i.hasToolApproval,
    label: () => 'Add an approval to a tool',
    reason: () => 'A person signs off before the tool runs.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/policies' }),
  },
  {
    id: 'grow-delivery-report',
    kind: 'grow',
    intents: ALL,
    permission: 'manage_budgets',
    precondition: (i) => i.deliveryReportEnabled !== null,
    done: (i) => i.deliveryReportEnabled === true,
    label: () => 'Schedule the Delivery Report',
    reason: () => 'A weekly summary of what agents delivered.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/delivery-reports' }),
  },
  {
    id: 'grow-second-agent',
    kind: 'grow',
    intents: ['govern'],
    permission: 'manage_agents',
    precondition: (i) => connected(i) >= 1,
    done: (i) => connected(i) >= 2,
    label: () => 'Onboard a second agent',
    reason: () => 'Compare agents side by side.',
    fingerprint: () => '1',
    target: () => ({ href: '/console/agents' }),
  },
  {
    id: 'grow-invite',
    kind: 'grow',
    intents: ALL,
    permission: 'invite_users',
    precondition: (i) => i.userManagementEnabled,
    done: (i) => i.enabledUsersCount > 1,
    label: () => 'Invite a teammate',
    reason: () => 'Share approvals and visibility.',
    fingerprint: () => '1',
    target: () => ({ action: 'open-invite' }),
  },
];

/**
 * The intents a step may match: the declared one, plus whatever the
 * account's state shows. Agents mean the account governs; flows mean it
 * runs flows. Declared intent alone decides only while it has neither.
 */
export function effectiveIntents(i: GuideInputs): ReadonlySet<GuideIntent> {
  const intents = new Set<GuideIntent>([i.intent]);
  if (i.totalAgentsCount > 0) intents.add('govern');
  if (i.hasFlows) intents.add('flows');
  return intents;
}

/**
 * Every applicable step, ranked fix, setup, grow, then catalogue order.
 *
 * A step applies when one of its intents is effective, the viewer holds its
 * permission (everything, when RBAC is off) and its precondition holds. A
 * skip counts only while the step's fingerprint is the one stored.
 */
export function resolveGuideSteps(
  i: GuideInputs,
  skipped: Record<string, string>
): ResolvedStep[] {
  const intents = effectiveIntents(i);
  const resolved: ResolvedStep[] = [];
  GUIDE_STEPS.forEach((def) => {
    if (!def.intents.some((intent) => intents.has(intent))) return;
    if (def.permission && !hasPermission(i.permissions, def.permission)) {
      return;
    }
    if (!def.precondition(i)) return;
    const fingerprint = def.fingerprint(i);
    resolved.push({
      id: def.id,
      kind: def.kind,
      label: def.label(i),
      reason: def.reason(i),
      done: def.done(i),
      skipped: skipped[def.id] === fingerprint,
      fingerprint,
      target: def.target(i),
    });
  });
  if (i.recommendation) {
    const fingerprint = i.recommendation.href;
    resolved.push({
      id: RECOMMENDATION_STEP_ID,
      kind: 'grow',
      label: i.recommendation.title,
      reason: i.recommendation.reason,
      done: false,
      skipped: skipped[RECOMMENDATION_STEP_ID] === fingerprint,
      fingerprint,
      target: { href: i.recommendation.href },
    });
  }
  // Array.prototype.sort is stable, so catalogue order holds within a kind.
  return resolved.sort((a, b) => KIND_ORDER[a.kind] - KIND_ORDER[b.kind]);
}

/** A step still asking for something: not done and not skipped. */
export function isOpenStep(step: ResolvedStep): boolean {
  return !step.done && !step.skipped;
}

/**
 * The collapsed card: the first three open steps.
 *
 * `pinned` names steps already on screen during this load. They keep their
 * place even once done, so a later response ticks a row instead of swapping
 * it for another (DESIGN.md, Next steps and the flash it used to cause). A
 * skipped step always leaves.
 */
export function collapsedGuideSteps(
  all: ResolvedStep[],
  pinned: ReadonlySet<string> = new Set()
): ResolvedStep[] {
  return all
    .filter(
      (step) => !step.skipped && (isOpenStep(step) || pinned.has(step.id))
    )
    .slice(0, COLLAPSED_STEP_LIMIT);
}

/**
 * Keep steps already on screen in the list when they stop applying.
 *
 * A fix step applies only while its count is above zero, so fixing it
 * removes it from {@link resolveGuideSteps}. A row the reader has seen
 * must tick instead of vanishing: a pinned fix step that dropped out comes
 * back as done, in its old place. Other pinned steps that dropped out (a
 * permission or a feature flag changed) keep their last state.
 */
export function retainPinnedSteps(
  all: ResolvedStep[],
  previous: ReadonlyMap<string, ResolvedStep>
): ResolvedStep[] {
  const present = new Set(all.map((step) => step.id));
  const kept = [...all];
  for (const [id, step] of previous) {
    if (present.has(id)) continue;
    kept.push(step.kind === 'fix' ? { ...step, done: true } : step);
  }
  const order = new Map<string, number>(
    GUIDE_STEPS.map((def, index) => [def.id, index])
  );
  const rank = (step: ResolvedStep) =>
    KIND_ORDER[step.kind] * 100 + (order.get(step.id) ?? 99);
  return kept.sort((a, b) => rank(a) - rank(b));
}

/** False while any compliance count is still loading (`null`). */
export function guideInputsResolved(i: Partial<GuideInputs>): boolean {
  return (
    i.discoveredNotOnboarded !== null &&
    i.unapprovedExtensions !== null &&
    i.outsideRequiredRunner !== null
  );
}
