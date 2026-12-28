/**
 * The one condition a rule draft from the Preloop agent can carry, such as
 * "state == closed", "amount > 50" or "note empty". The server writes it in
 * this form after it checked the argument against the tool.
 */
import { operatorWords } from './rule-page-draft';

export interface AgentCondition {
  argument: string;
  comparison: string;
  value: string;
}

export function readCondition(text: string): AgentCondition | null {
  const found =
    /^(?:args\.)?([A-Za-z_][\w-]*)\s+(?:(empty)|(\S+)\s+(\S.*))$/u.exec(
      text.trim()
    );
  if (!found) return null;
  const [, argument, empty, comparison, value] = found;
  if (empty) return { argument, comparison: 'empty', value: '' };
  return Object.prototype.hasOwnProperty.call(operatorWords, comparison)
    ? { argument, comparison, value: value.trim() }
    : null;
}

/** "state is closed", in the words of the rule editor. */
export function conditionText(text: string): string {
  const found = readCondition(text);
  return found
    ? [found.argument, operatorWords[found.comparison], found.value]
        .filter(Boolean)
        .join(' ')
    : text;
}
