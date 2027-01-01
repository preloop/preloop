import { scriptCharacterLimit } from '../utils/code-inspection';
import type { BlanketRemovals } from '../api';
import { ruleActionLabel } from '../utils/rule-actions';
import { confirmDialog } from './confirm-dialog';

export const scriptPresetName = 'Inspect scripts on this tool';
export const scriptLimit = `Scripts Preloop cannot fully read, including scripts over ${scriptCharacterLimit} characters, need approval.`;

/** Only the exact rules in this question may be removed by the save. */
export function confirmScriptReplacement(
  removals: BlanketRemovals
): Promise<boolean> {
  const rules = Object.entries(removals).flatMap(([tool, rows]) =>
    rows.map((row) => tool + ' · ' + ruleActionLabel(row.action))
  );
  return confirmDialog({
    title:
      rules.length === 1
        ? 'Remove the earlier rule?'
        : 'Remove the earlier rules?',
    message:
      (rules.length === 1
        ? 'This rule matches every call before the preset can run.'
        : 'These rules match every call before the preset can run.') +
      '\n' +
      rules.join('\n'),
    detail:
      'Remove and save replaces the listed rules with the preset. Cancel keeps your current rules.',
    confirmLabel: 'Remove and save',
    variant: 'danger',
    consoleForm: true,
  });
}
