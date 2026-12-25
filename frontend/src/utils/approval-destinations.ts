import { approvalRouteLabel } from './approval-route-label';
/**
 * Who sees an approval request, in words, from an approval route.
 *
 * The rule preview and the save toast both answer "who approves this and
 * where": a rule that asks for approval is only half set up until the
 * operator knows where the request will show up.
 */

/** The workflow fields this module reads. */
export interface WorkflowLike {
  id: string;
  name: string;
  approval_type?: string;
  is_default?: boolean;
  notification_channels?: string[];
}

const CHANNEL_WORDS: Record<string, string> = {
  email: 'email',
  slack: 'Slack',
  mattermost: 'Mattermost',
  teams: 'Microsoft Teams',
  mobile_push: 'the mobile app',
  webhook: 'a webhook',
};

/** Workflow types that post to a chat channel of their own. */
const CHAT_TYPES = new Set(['slack', 'mattermost', 'teams']);

/**
 * The workflow a rule's approval goes to: the named one, else the default.
 *
 * Args:
 *   workflows: The account's approval routes.
 *   name: The workflow name the rule names, if any.
 *
 * Returns:
 *   The workflow, or `null` when none is known.
 */
export function workflowForRule(
  workflows: readonly WorkflowLike[],
  name?: string | null
): WorkflowLike | null {
  const named = name ? workflows.find((w) => w.name === name) : undefined;
  return named ?? workflows.find((w) => w.is_default) ?? null;
}

/**
 * Where a workflow's requests show up, as a list a sentence can join.
 * The console is always one place: every request waits in Approvals.
 */
export function approvalDestinations(workflow: WorkflowLike): string[] {
  const places = ['the console'];
  const add = (word: string | undefined) => {
    if (word && !places.includes(word)) places.push(word);
  };
  if (workflow.approval_type && CHAT_TYPES.has(workflow.approval_type)) {
    add(CHANNEL_WORDS[workflow.approval_type]);
  }
  for (const channel of workflow.notification_channels ?? []) {
    add(CHANNEL_WORDS[channel]);
  }
  return places;
}

/** True when the workflow already posts to Slack. */
export function postsToSlack(workflow: WorkflowLike): boolean {
  return (
    workflow.approval_type === 'slack' ||
    (workflow.notification_channels ?? []).includes('slack')
  );
}

/** "a, b and c". */
export function joinWords(words: readonly string[]): string {
  if (words.length <= 1) return words.join('');
  return `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
}

/** "Approvals go to Default Approval Route: the console and email." */
export function approvalDestinationSentence(workflow: WorkflowLike): string {
  return `Approvals go to ${approvalRouteLabel(workflow.name)}: ${joinWords(
    approvalDestinations(workflow)
  )}.`;
}

/** Where the workflow is edited: the Tools page opens its dialog. */
export function workflowEditHref(workflow: WorkflowLike): string {
  return `/console/inbox/approval-routes?edit_workflow=${encodeURIComponent(workflow.id)}`;
}
