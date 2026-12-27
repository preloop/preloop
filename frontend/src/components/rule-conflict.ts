import { savedBesideDraft } from './saved-beside-draft';
import { actions, type Draft, type Rule } from './rule-matches';

const text = (rule: Pick<Rule, 'description'>): string =>
  rule.description || 'No name';
const when = (expression?: string): string =>
  !expression || expression === 'true' ? 'Every call' : expression;

/** Whether two reads of a rule say the same thing. */
export function sameSavedRule(now: Rule, before?: Rule): boolean {
  const facts = (rule: Rule): string =>
    JSON.stringify([
      rule.description || '',
      rule.condition_expression || 'true',
      rule.action,
      rule.is_enabled,
      rule.approval_workflow_id || null,
      rule.approval_behavior || null,
      !!rule.member_decides,
    ]);
  return !!before && facts(now) === facts(before);
}

/** What somebody else saved, beside the draft it would overwrite. */
export function ruleConflict(
  saved: Rule | undefined,
  draft: Draft,
  keep: () => void,
  useSaved: () => void
): unknown {
  const kept = draft.keep_enabled ? saved?.is_enabled : draft.is_enabled;
  const rows: [string, string, string][] = saved
    ? [
        ['Name', text(saved), text(draft)],
        [
          'When',
          when(saved.condition_expression),
          when(draft.condition_expression),
        ],
        ['Decision', actions[saved.action], actions[draft.action]],
        ['State', saved.is_enabled ? 'On' : 'Off', kept ? 'On' : 'Off'],
      ]
    : [];
  if (
    saved?.action === 'require_approval' &&
    draft.action === 'require_approval' &&
    (saved.approval_workflow_id || '') !== (draft.workflow_id || '')
  )
    rows.push(['Approval route', 'Another route', 'The route in your draft']);
  return savedBesideDraft({
    what: 'rule',
    deleted: !saved,
    rows,
    keep: draft.remove && !saved ? undefined : keep,
    keepLabel: saved ? undefined : 'Review as a new rule',
    useSaved,
  });
}
