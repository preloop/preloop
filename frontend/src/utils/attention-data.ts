import { isNewConsole } from './console-preferences';
import { pendingPolicyProposals } from '../policy-proposals-api';
import { loadExtensionAttentionItems } from './attention-extension';
import { loadMCPFindings } from '../mcp-findings-api';
import {
  getAccountAgents,
  getAttentionDismissals,
  DISMISSALS_UNSUPPORTED,
  type AttentionDismissal,
  getAccountGatewayUsageSearch,
  getAccountGatewayUsageSummary,
  getAccountRuntimeSessions,
  getBudgetPolicies,
  getFlowExecutions,
  getModelPriceOverrides,
  listApprovalRequests,
  type BudgetPolicy,
} from '../api';
import type {
  AccountGatewayUsageSummaryResponse,
  GatewayUsageSearchResultItem,
  ManagedAgentSummary,
  RuntimeSessionSummary,
} from '../types';
import type {
  AttentionApproval,
  AttentionFlowExecution,
  AttentionInputs,
  AttentionPriceOverride,
} from './attention';
import { getFlowGovernor } from '../flow-governor-api';
import { loadClassifierStatus, loadPolicyNoticeData } from './attention-policy';
import { parseUTCDate } from './date';
import { getSessionSummarySetting } from '../session-summary-api';
import {
  getSpendOutliers,
  type SpendOutlierFinding,
} from '../spend-outliers-api';

const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * One place that decides which requests feed `deriveAttentionItems`.
 *
 * The Overview hero count and the Attention page used to fetch their own
 * inputs with different parameters (approvals filtered by expiry on one side,
 * `limit: 200` agents that the API rejects with a 422 on the other, ten mixed
 * flow executions versus the twenty-five most recent failures), so the same
 * account showed "3 need attention" next to a page listing nine items. Both
 * call this loader now, so a disagreement means a bug in the derivation, not
 * in the fetch parameters.
 *
 * The agents limit is 100 because that is the maximum the `/api/v1/agents`
 * endpoint accepts (`limit: int = Query(20, ge=1, le=100)`); anything larger
 * is a 422 that silently empties the Agents section.
 */
export const ATTENTION_QUERY = {
  approvalsLimit: 100,
  agentsLimit: 100,
  sessionsLimit: 100,
  sessionsWindowDays: 7,
  executionsLimit: 25,
  gatewayFailuresLimit: 12,
  usageWindowDays: 30,
} as const;

/**
 * The API still reports a request as `pending` after its expiry passes
 * (backend issue #335), and nobody can act on one of those. The Overview
 * filtered them out and the Attention page did not, which is how the same
 * account showed two different approval counts. The filter lives here so
 * there is one answer for both views; the backend should flip those rows to
 * `expired` separately.
 */
function isUnexpiredPendingApproval(
  approval: AttentionApproval,
  now: Date
): boolean {
  if (approval.status && approval.status !== 'pending') {
    return false;
  }
  if (!approval.expires_at) {
    return true;
  }
  return parseUTCDate(approval.expires_at).getTime() > now.getTime();
}

export interface LoadedAttentionInputs extends AttentionInputs {
  /**
   * False when the server has no dismissals endpoint (older deployment): the
   * page hides its dismiss controls instead of showing buttons that 404.
   */
  dismissalsSupported: boolean;
}

/**
 * Inputs the caller already has in hand.
 *
 * The Overview fetches approvals, agents, budget policies and a usage
 * breakdown for its own cards, and used to make the attention loader fetch
 * all four again a second later. Anything passed here is used as-is and
 * costs no request; anything left out is fetched exactly as before, so a
 * caller with nothing to share behaves identically.
 */
export interface PrefetchedAttentionInputs {
  approvals?: AttentionApproval[];
  agents?: ManagedAgentSummary[];
  sessions?: RuntimeSessionSummary[];
  executions?: AttentionFlowExecution[];
  budgetPolicies?: BudgetPolicy[];
  usageSummary?: AccountGatewayUsageSummaryResponse | null;
}

export interface LoadAttentionInputsOptions {
  /** Injected in tests and by callers that already know "now". */
  now?: Date;
  /** Skip the budget policies call when billing is off (it 403s). */
  includeBudgetPolicies?: boolean;
  /** Data the caller already fetched; each entry removes one request. */
  prefetched?: PrefetchedAttentionInputs;
  /**
   * Fetch resolved requests for the "Answered, not picked up" lane. The
   * Overview strip does not draw that lane and passes false.
   */
  includeAnsweredItems?: boolean;
  /** Load MCP inventory only when opening a direct link to a finding. */
  includeMCPFindings?: boolean;
  /** Deliver actionable approvals without waiting for background analytics. */
  onApprovalsLoaded?: (approvals: AttentionApproval[]) => void;
  /** Preview answers only once we can exclude previously dismissed ones. */
  onAnswersLoaded?: (
    answers: AttentionApproval[],
    dismissals: AttentionDismissal[]
  ) => void;
}

/**
 * Fetches every input of the attention rules. Individual failures (a 403 for a
 * permission this operator lacks, a 422, a flaky endpoint) drop that one input
 * instead of failing the whole page, exactly like the page-level
 * `Promise.allSettled` it replaces.
 */
export async function loadAttentionInputs(
  options: LoadAttentionInputsOptions = {}
): Promise<LoadedAttentionInputs> {
  const mcpFindings = options.includeMCPFindings ? loadMCPFindings() : [];
  const extensionItems = loadExtensionAttentionItems();
  const now = options.now || new Date();
  const sessionsStart = new Date(
    now.getTime() - ATTENTION_QUERY.sessionsWindowDays * DAY_MS
  ).toISOString();
  const usageStart = new Date(
    now.getTime() - ATTENTION_QUERY.usageWindowDays * DAY_MS
  ).toISOString();
  const prefetched = options.prefetched || {};
  // Started alongside the others; never rejects (see loadPolicyNoticeData).
  const policyProposals = pendingPolicyProposals().catch(() => []);
  const policyNoticeData = loadPolicyNoticeData();
  const classifierStatus = loadClassifierStatus();
  // The governor's active holds (#2542). Fails soft: an older server, or an
  // operator without view_flows, simply has no hold items.
  const flowGovernor = getFlowGovernor({ passive: true }).catch(() => null);
  // Fails soft: an older server has no such setting and shows no item.
  const sessionSummaries = getSessionSummarySetting().catch(() => null);
  const pendingRequest = (
    prefetched.approvals
      ? Promise.resolve(prefetched.approvals)
      : listApprovalRequests({
          status: 'pending',
          ...(isNewConsole() && { inbox: true }),
          limit: ATTENTION_QUERY.approvalsLimit,
        })
  ).then((approvals) => {
    const pending = Array.isArray(approvals)
      ? approvals.filter((approval) =>
          isUnexpiredPendingApproval(approval, now)
        )
      : [];
    options.onApprovalsLoaded?.(pending);
    return pending;
  });
  const dismissalsRequest = getAttentionDismissals();
  const answersRequest =
    options.includeAnsweredItems === false
      ? Promise.resolve([] as AttentionApproval[])
      : // Approved and declined are both answers (a skipped to-do is a
        // decline); the backend delivers either to the asking agent.
        Promise.all(
          (['approved', 'declined'] as const).map((status) =>
            listApprovalRequests({
              status,
              uncollected_human_items: true,
              limit: ATTENTION_QUERY.approvalsLimit,
            })
          )
        ).then((lists) => lists.flat());
  if (options.onAnswersLoaded && options.includeAnsweredItems !== false) {
    // Keep these inputs independent in the full load if either request fails.
    void Promise.all([answersRequest, dismissalsRequest]).then(
      ([answers, dismissed]) => {
        options.onAnswersLoaded?.(
          answers,
          dismissed === DISMISSALS_UNSUPPORTED ? [] : dismissed
        );
      },
      () => undefined
    );
  }

  const [
    approvals,
    agents,
    sessions,
    executions,
    failures,
    policies,
    summary,
    dismissals,
    priceOverrides,
    spendOutliers,
    answeredItems,
  ] = await Promise.allSettled([
    pendingRequest,
    prefetched.agents
      ? Promise.resolve({ items: prefetched.agents })
      : getAccountAgents({ status: 'all', limit: ATTENTION_QUERY.agentsLimit }),
    prefetched.sessions
      ? Promise.resolve({ items: prefetched.sessions })
      : getAccountRuntimeSessions({
          status: 'all',
          limit: ATTENTION_QUERY.sessionsLimit,
          includePromptPreviews: false,
          startDate: sessionsStart,
        }),
    prefetched.executions
      ? Promise.resolve(prefetched.executions)
      : getFlowExecutions({
          part: 'page',
          status: 'FAILED',
          limit: ATTENTION_QUERY.executionsLimit,
        }),
    getAccountGatewayUsageSearch({
      limit: ATTENTION_QUERY.gatewayFailuresLimit,
    }),
    prefetched.budgetPolicies
      ? Promise.resolve(prefetched.budgetPolicies)
      : options.includeBudgetPolicies === false
        ? Promise.resolve([] as BudgetPolicy[])
        : getBudgetPolicies(),
    // The breakdown is what turns "336 requests unpriced" into "these seven
    // models have no price", which is the part somebody can act on. Always
    // a fixed ATTENTION_QUERY.usageWindowDays window so Overview and
    // /console/attention agree, unless the caller already holds a breakdown
    // over the same window and hands it in.
    prefetched.usageSummary
      ? Promise.resolve(prefetched.usageSummary)
      : getAccountGatewayUsageSummary({
          startDate: usageStart,
          includeBreakdown: true,
          // The rules read only the per-model rollup. Asking for every
          // section made this the slowest call on Overview (#1582).
          breakdowns: ['models'],
        }),
    dismissalsRequest,
    // An override is a price, including one of $0. Without this the console
    // asks for a price somebody set a month ago. A 403 on an account without
    // the feature drops the list, and the rules fall back to spend.
    //
    // Passive: nobody asked for this list. It loads with the dashboard, and
    // on a plan without the `price_overrides` capability the endpoint answers
    // 402, which used to open the upgrade dialog on the first screen a new
    // Free account ever sees.
    getModelPriceOverrides({ activeOnly: true, passive: true }),
    // Findings the server already evaluated (#960). A 403 for an operator
    // without cost access drops the section like any other input.
    getSpendOutliers(),
    answersRequest,
  ]);

  const dismissalList =
    dismissals.status === 'fulfilled' &&
    dismissals.value !== DISMISSALS_UNSUPPORTED
      ? (dismissals.value as AttentionDismissal[])
      : [];
  const extensions = await extensionItems;

  return {
    deliveryReports: extensions.deliveryReports,
    mcpFindings: await mcpFindings,
    extensionItems: extensions.items,
    approvals:
      approvals.status === 'fulfilled' && Array.isArray(approvals.value)
        ? (approvals.value as AttentionApproval[]).filter((approval) =>
            isUnexpiredPendingApproval(approval, now)
          )
        : [],
    agents:
      agents.status === 'fulfilled'
        ? ((agents.value.items || []) as ManagedAgentSummary[])
        : [],
    sessions:
      sessions.status === 'fulfilled'
        ? ((sessions.value.items || []) as RuntimeSessionSummary[])
        : [],
    executions:
      executions.status === 'fulfilled' && Array.isArray(executions.value)
        ? (executions.value as AttentionFlowExecution[])
        : [],
    gatewayFailures:
      failures.status === 'fulfilled'
        ? (
            (failures.value.items || []) as GatewayUsageSearchResultItem[]
          ).filter((item) => item.outcome !== 'success')
        : [],
    budgetPolicies:
      policies.status === 'fulfilled' && Array.isArray(policies.value)
        ? (policies.value as BudgetPolicy[])
        : [],
    usageSummary:
      summary.status === 'fulfilled' && summary.value
        ? (summary.value as AccountGatewayUsageSummaryResponse)
        : null,
    priceOverrides:
      priceOverrides.status === 'fulfilled' &&
      Array.isArray(priceOverrides.value)
        ? (priceOverrides.value as AttentionPriceOverride[])
        : [],
    spendOutliers:
      spendOutliers.status === 'fulfilled' && Array.isArray(spendOutliers.value)
        ? (spendOutliers.value as SpendOutlierFinding[])
        : [],
    // The derivation checks delivery rules and supports older servers that
    // ignore uncollected_human_items.
    answeredItems:
      answeredItems.status === 'fulfilled' && Array.isArray(answeredItems.value)
        ? (answeredItems.value as AttentionApproval[])
        : [],
    policyProposals: await policyProposals,
    policyNotices: (await policyNoticeData).notices,
    classifierStatus: await classifierStatus,
    policyBlocks: (await policyNoticeData).blocks,
    flowGovernor: await flowGovernor,
    sessionSummaries: await sessionSummaries,
    dismissals: dismissalList,
    dismissalsSupported:
      dismissals.status === 'fulfilled' &&
      dismissals.value !== DISMISSALS_UNSUPPORTED,
  };
}
