/** Lists other than the agent's own. The server names one only to its readers. */
const OTHER_LISTS: Record<string, string> = {
  by_flow: 'the model list of the flow',
  by_key: 'the model list of your API key',
  elsewhere: 'another model list',
};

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
  const other = OTHER_LISTS[kind.replace(/^model_not_allowed_(also_)?/, '')];
  if (!other || !kind.startsWith('model_not_allowed_')) return null;
  return kind.startsWith('model_not_allowed_also_')
    ? `${start}: ${model} is not allowed for this agent, and ${other} refuses it too`
    : `${start}: ${other} refuses ${model}`;
}
