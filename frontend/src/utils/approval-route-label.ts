// This is a stored lookup key. Never send its display label in a policy or edit.
const DEFAULT_WORKFLOW_NAME = 'Default Approval Workflow';

export function approvalRouteLabel(name: string): string {
  return name === DEFAULT_WORKFLOW_NAME ? 'Default Approval Route' : name;
}

/** Relabel the generated sentence without rewriting a custom name or policy. */
export function approvalRouteSentence(sentence: string): string {
  const suffix = `ask for approval using ${DEFAULT_WORKFLOW_NAME}.`;
  return sentence.endsWith(suffix)
    ? sentence.slice(0, -suffix.length) +
        `ask for approval using ${approvalRouteLabel(DEFAULT_WORKFLOW_NAME)}.`
    : sentence;
}
