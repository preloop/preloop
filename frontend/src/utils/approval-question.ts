import { consoleHref } from '../console-route-aliases';
import type { ApprovalRequest } from '../types';
import { approvalRequesterName } from './approval-identity';

export function approvalTarget(request: ApprovalRequest): string | undefined {
  const context = request.rule_context;
  if (context?.source === 'model_io_rule') {
    return request.tool_args.target === 'model.response'
      ? 'model.response'
      : 'model.request';
  }
  if (context?.source === 'sensitive_data_rule') {
    return context.target === 'tool.result' ||
      request.tool_args.target === 'tool.result'
      ? 'tool.result'
      : 'tool.args';
  }
  return undefined;
}

export function approvalQuestion(request: ApprovalRequest): string {
  const target = approvalTarget(request);
  const model = request.tool_args.model || 'the model';
  const requester = approvalRequesterName(
    request,
    target?.startsWith('model.') &&
      typeof request.tool_args.requester === 'string'
      ? request.tool_args.requester
      : undefined
  );
  const summary = request.rule_context?.detector_summary;
  let action = `run ${request.tool_name}`;
  if (target === 'model.request') action = `send a prompt to ${model}`;
  if (target === 'model.response') action = `receive a response from ${model}`;
  if (target === 'tool.result')
    action = `receive the result from ${request.tool_name}`;

  let reason = '';
  if (summary?.['classifier.flagged']) {
    const classifier = summary['classifier.name'] || 'sensitive-info';
    const category = summary['classifier.category'] || 'sensitive';
    const confidence = summary['classifier.confidence'];
    const score =
      typeof confidence === 'number'
        ? ` (confidence ${confidence.toFixed(2)})`
        : '';
    reason = ` that the ${classifier} classifier flagged as ${category}${score}`;
  } else if (summary?.['pii.found']) {
    reason = ' with content flagged by the sensitive data policy';
  }
  return `${requester} wants to ${action}${reason}. Allow it?`;
}

/**
 * Classifier verdict timing for a held request, from its detector summary.
 *
 * The approver already sees this request, so the latency and cache flag add
 * no content. Returns null when no classifier ran.
 */
export function classifierTiming(request: ApprovalRequest): string | null {
  const summary = request.rule_context?.detector_summary;
  const latency = summary?.['classifier.latency_ms'];
  if (typeof latency !== 'number') return null;
  const name = summary?.['classifier.name'] || 'classifier';
  const cached = summary?.['classifier.cache_hit'];
  const source =
    cached === true ? ' (cached)' : cached === false ? ' (fresh)' : '';
  return `${name} verdict in ${Math.round(latency)} ms${source}`;
}

const TOOL_RULE_SOURCES = new Set([
  'tool_access_rule',
  'tool_default_workflow',
  'agent_permission_hook',
  'unknown_tools_default',
  'rule_evaluation_error',
]);

/** A native hook escalation has no matched rule to anchor the draft against. */
export function isUnmatchedHookCall(request: ApprovalRequest): boolean {
  if (request.rule_context)
    return request.rule_context.source === 'agent_permission_hook';
  const args = request.tool_args;
  return Boolean(
    args?._preloop_tool_origin || args?._preloop_source || args?._preloop_origin
  );
}

/** Destination for writing a rule manually from an incomplete hook record. */
export function hookToolsTab(request: ApprovalRequest): 'mcp' | 'native' {
  return request.tool_args?._preloop_tool_origin === 'mcp' ||
    request.tool_name?.startsWith('mcp__')
    ? 'mcp'
    : 'native';
}

function hookRuleTargetIssue(request: ApprovalRequest): string | null {
  if (!isUnmatchedHookCall(request)) return null;
  if (hookToolsTab(request) === 'mcp') {
    return 'The hook did not verify which connected MCP server handled this call. Choose its server and tool to write a rule.';
  }
  if (!request.tool_configuration_id) {
    return 'This request did not retain its tool configuration. Choose the native tool to create a rule.';
  }
  return null;
}

export const OWNER_CONSENT_RULE_REASON =
  'Owner consent can’t be used to create a tool rule.';

const REDACTED_REASON =
  'Call arguments were redacted, so they can’t be used to create a rule.';

/** Explain the first constraint that prevents reusing a stored call. */
function draftIssue(request: ApprovalRequest): string | null {
  const context = request.rule_context;
  if (context?.source === 'subject_scoped_rule')
    return 'Edit the existing agent or API key rule that required this approval.';
  if (context?.source === 'registry')
    return 'This approval covers a tool route. Create the rule in Tools.';
  if (
    context?.source === 'model_io_rule' ||
    context?.source === 'sensitive_data_rule'
  )
    return 'A content policy required this approval. Edit that policy to change future approvals.';
  if (context?.source && !TOOL_RULE_SOURCES.has(context.source))
    return 'This approval is outside the scope of tool access rules.';
  if (context?.source === 'rule_evaluation_error' && !context.rule_id)
    return 'The failed rule could not be identified. Review the tool’s rules first.';

  const args = request.tool_args;
  if (context?.reference_only || args?._preloop_reference === true)
    return 'Only a reference to this call was stored. A rule needs the original arguments.';
  if (context?.tool_args_redacted) return REDACTED_REASON;
  if (
    !args ||
    context?.has_held_content ||
    '_preloop_sealed_args' in args ||
    '_preloop_policy_held_args' in args
  )
    return 'The original call arguments are unavailable for rule creation.';

  // Older records predate the storage flag. Their redaction tokens can
  // occur inside a longer string, including inside nested argument values.
  const stored = JSON.stringify(args);
  if (stored.includes('[REDACTED:') || stored.includes('***REDACTED***'))
    return REDACTED_REASON;
  return null;
}

/** Keep the editor link and its alternative explanation mutually exclusive. */
export function approvalRuleAction(
  request: ApprovalRequest,
  argumentSelection?: 'none'
): { href: string; reason: null } | { href: null; reason: string } | null {
  if (request.is_question) return null;
  if (request.tool_name === 'owner_consent')
    return { href: null, reason: OWNER_CONSENT_RULE_REASON };
  const hookIssue = hookRuleTargetIssue(request);
  if (hookIssue) return { href: null, reason: hookIssue };
  const issue = draftIssue(request);
  if (issue) {
    const reason = isUnmatchedHookCall(request)
      ? 'The original call arguments are unavailable. Choose the native tool to write a rule.'
      : issue;
    return { href: null, reason };
  }
  const selection = argumentSelection ? '&select_arguments=none' : '';
  return {
    href: consoleHref(
      `/console/rule-editor?from_approval=${encodeURIComponent(request.id)}${selection}`
    ),
    reason: null,
  };
}

/** Link only calls whose stored payload contains the original arguments. */
export function approvalRuleHref(
  request: ApprovalRequest,
  argumentSelection?: 'none'
): string | null {
  return approvalRuleAction(request, argumentSelection)?.href ?? null;
}
