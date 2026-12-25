/**
 * Why a session has no summary, when a model list is the reason. Other
 * reasons (a provider error, an empty answer) are not the reader's to fix and
 * keep the plain sentence. `stale` is a session that keeps an older summary.
 */
export function summaryRefusal(
  reason: string | null | undefined,
  stale = false
): string | null {
  const [kind, ...rest] = (reason || '').split(':');
  const model = rest.join(':');
  if (!model) return null;
  const start = stale ? 'Summary not updated' : 'No summary';
  if (kind === 'model_not_allowed')
    return `${start}: ${model} is not allowed for this agent`;
  if (kind === 'model_not_allowed_elsewhere')
    return `${start}: another model list refuses ${model}`;
  return null;
}
