import { visibleLine } from '../utils/visible-text';
import type { ConfirmDialogOptions } from '../components/confirm-dialog';
import { consoleHref } from '../console-route-aliases';
/**
 * What an approval request offers, by status and expiry.
 *
 * The list row, the bulk bar and the request page each spelled out "pending,
 * not expired, not a question" in their own words. The predicate lives here
 * now; the surfaces keep their own rendering (the request page decides with a
 * comment box and an "always allow" checkbox, which is a form, not a button
 * row) but they all ask this module what is on offer.
 */
import type { ApprovalRequest } from '../types';
import {
  awaitsMyDecision,
  isUnexpiredPendingRequest,
} from '../utils/approvals';
import type { ResourceAction } from '../components/resource-actions';
import { defineActions, type ActionContext } from './registry';

export interface ApprovalActionContext extends ActionContext {
  /** True while this request's decision is being posted. */
  busy?: boolean;
  /** Re-read at click time, so a row cannot decide a request that expired. */
  now?: number;
  onApprove?: (request: ApprovalRequest) => void;
  onDeny?: (request: ApprovalRequest) => void;
  /** List rows link to the request page; the page itself does not. */
  includeDetails?: boolean;
}

/**
 * The one confirmation before a denial. It says what happens to the call and
 * who hears about it.
 *
 * @param call The tool, the agent that asked, and how many approvals the
 *   request needs. With several, one denial can be a vote, so the text does
 *   not promise that the request ends. Nor does it when the number is unknown.
 */
export function denyConfirmation(call: {
  tool: string;
  agent?: string | null;
  approvalsRequired?: number | null;
}): ConfirmDialogOptions {
  const agent = visibleLine(call.agent || 'The agent');
  const tool = visibleLine(call.tool);
  const needed = call.approvalsRequired;
  return {
    title: 'Deny this request?',
    ...(needed === 1
      ? {
          message: `${tool} will not run.`,
          detail: `${agent} is told it was denied.`,
        }
      : {
          message: needed
            ? `${tool} will not run unless enough other people approve it.`
            : `${tool} will not run, unless this request needs several approvals and others give them.`,
          detail: `${agent} is told when the request closes.`,
        }),
    confirmLabel: 'Deny',
    variant: 'danger',
  };
}

/**
 * A question is answered in its own panel, not approved or denied.
 *
 * Only the server's word counts. An `is_question` argument is the agent's, and
 * a tool named `ask_user` can be somebody else's. The name decides only when
 * the server said nothing.
 */
export function isApprovalQuestion(request: ApprovalRequest): boolean {
  return request.is_question ?? request.tool_name === 'ask_user';
}

/**
 * True when the request carries an answer form (`question_schema`).
 *
 * Such a request cannot be decided from a row or in bulk: the decision is the
 * filled-in form, and one shared comment cannot fill four different forms.
 * The row links to the page that can, and the server refuses the shortcut.
 * Only the server says so: an `input_schema` in `tool_args` can be an argument
 * of the call itself.
 */
export function requestNeedsForm(request: ApprovalRequest): boolean {
  if (request.has_answer_form === true) return true;
  return Object.keys(request.question_schema?.properties ?? {}).length > 0;
}

/**
 * True when an approver changed the call. A row has no room for both versions,
 * so it leads to the page that shows them instead of offering Approve.
 */
export function hasChangedArguments(request: {
  argument_changes?: readonly unknown[] | null;
}): boolean {
  return !!request.argument_changes?.length;
}

/** Pending, unexpired and not a question: the requests a person can decide. */
export function hasExternalDecision(request: ApprovalRequest): boolean {
  return (
    Boolean(request.external_url) ||
    ['waiting', 'notify'].includes(request.external_handoff_state ?? '')
  );
}

export function isDecidableRequest(
  request: ApprovalRequest,
  now: number = Date.now()
): boolean {
  return (
    awaitsMyDecision(request, now) &&
    !isApprovalQuestion(request) &&
    !hasExternalDecision(request)
  );
}

export function approvalDetailUrl(request: ApprovalRequest): string {
  return consoleHref(`/console/approval/${encodeURIComponent(request.id)}`);
}

export function approvalActions(
  request: ApprovalRequest,
  ctx: ApprovalActionContext = {}
): ResourceAction[] {
  const now = ctx.now ?? Date.now();
  const busy = ctx.busy === true;
  return defineActions(
    request,
    [
      {
        id: 'approve',
        label: 'Approve',
        icon: 'check-lg',
        variant: 'success',
        loading: busy,
        disabled: busy,
        available: (item) =>
          isDecidableRequest(item, now) &&
          !requestNeedsForm(item) &&
          !(
            ctx.includeDetails &&
            (hasChangedArguments(item) || item.require_reason)
          ),
        onClick: ctx.onApprove ? () => ctx.onApprove!(request) : undefined,
      },
      // Denying stops the agent, so it confirms first (DESIGN.md).
      {
        id: 'deny',
        label: 'Deny',
        icon: 'x-lg',
        variant: 'danger',
        outline: true,
        disabled: busy,
        available: (item) => isDecidableRequest(item, now),
        onClick: ctx.onDeny ? () => ctx.onDeny!(request) : undefined,
      },
      request.external_url
        ? {
            id: 'external-decision',
            label: 'Decide on external service',
            href: request.external_url,
          }
        : null,
      ctx.includeDetails
        ? {
            id: 'details',
            // A waiting request is opened to decide it, a settled one to read
            // it, and the link says which.
            label: !isUnexpiredPendingRequest(request, now)
              ? 'View'
              : requestNeedsForm(request)
                ? 'Open to answer'
                : hasChangedArguments(request)
                  ? 'Review changes'
                  : request.require_reason
                    ? 'Review'
                    : 'Details',
            href: approvalDetailUrl(request),
          }
        : null,
    ],
    ctx
  );
}
