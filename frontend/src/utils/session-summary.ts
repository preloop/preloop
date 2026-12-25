const REASONS: Record<string, string> = {
  budget_denied: 'a budget refused the call that writes it',
  plan_refused: 'the plan refused the call that writes it',
  no_default_model: 'this workspace has no default model to write it',
};

/**
 * Why a session has no summary, when somebody can change the reason. Others (a
 * provider error, an empty answer) are not the reader's to fix and keep the
 * plain sentence. `stale` is a session that keeps an older summary.
 */
export function summaryRefusal(
  reason: string | null | undefined,
  stale = false
): string | null {
  const why = REASONS[(reason || '').split(':')[0]];
  return why ? `${stale ? 'Summary not updated' : 'No summary'}: ${why}` : null;
}
