import { visibleApprovalArguments } from './approval-identity';
import { visibleLine } from './visible-text';

/** The longest command a title spells out before it is cut with an ellipsis. */
const COMMAND_LENGTH = 60;
/** A longer description is a text, not one line about the call. */
const WORDS_LENGTH = 160;
/** Quotes that would end the agent's words early and fake what follows. */
const QUOTES = /["\u201c-\u201f\u2033\u2036\u301d-\u301f\uff02]/g;

type Args = Record<string, unknown> | null | undefined;

/** The command of a shell call, or null for any other kind of call. */
export function callCommand(args: Args): string | null {
  const value = args?.command;
  if (typeof value === 'string') return value.trim() || null;
  return Array.isArray(value) &&
    value.length &&
    value.every((part) => typeof part === 'string')
    ? value.join(' ')
    : null;
}

/** The command on one line, cut with an ellipsis and its full length. */
export function commandLine(
  args: Args
): { text: string; length: number } | null {
  const command = callCommand(args);
  if (!command) return null;
  const line = visibleLine(command);
  return {
    text:
      line.length > COMMAND_LENGTH
        ? line.slice(0, COMMAND_LENGTH - 1) + '…'
        : line,
    length: Array.from(command).length,
  };
}

/**
 * What the agent said the command does, when it said so in one line. Hidden
 * characters are written out and its quotes are replaced, so the words cannot
 * pass for the end of the quote and another command after it.
 *
 * Only next to a command: elsewhere `description` is an ordinary argument,
 * such as the text of a new ticket.
 */
export function agentWords(args: Args): string | null {
  const said = args?.description;
  if (typeof said !== 'string' || !callCommand(args)) return null;
  const line = said.trim();
  if (!line || line.length > WORDS_LENGTH || /[\r\n]/.test(line)) return null;
  return visibleLine(line).replace(QUOTES, '\u2019');
}

/**
 * The title of a held command: the agent's own words, marked as its words,
 * then the tool and the command itself. The words never stand alone, because
 * they may not say what the command does. Null when the agent said nothing.
 */
export function agentCallTitle(
  who: string,
  tool: string,
  args: Args
): string | null {
  const words = agentWords(args);
  const command = commandLine(args);
  return words && command
    ? `“${words}”, says ${who} · ${tool}: ${command.text}`
    : null;
}

/**
 * Whether a summary is the server's own `Allow <tool> with <arguments>?`,
 * which repeats the call instead of saying what it is for.
 */
export function isGeneratedSummary(
  summary: string | null | undefined,
  tool: string
): boolean {
  const text = summary?.trim() ?? '';
  return (
    text === `Allow ${tool}?` ||
    (text.startsWith(`Allow ${tool} with `) && /[?…]$/.test(text))
  );
}

/**
 * The amounts the server put first in its own summary, such as
 * `amount 80.00 (sent as 8000 cents)`. The bare argument lacks the unit, so a
 * title that replaces the summary keeps them.
 */
export function summaryAmounts(summary: string, tool: string): string {
  const start = `Allow ${tool} with `;
  if (!summary.startsWith(start)) return '';
  const amount = String.raw`[\w-]+ -?[\d,]+\.\d\d \(sent as [^()]+\)`;
  return (
    new RegExp(`^${amount}(?:, ${amount})*`).exec(
      summary.slice(start.length)
    )?.[0] ?? ''
  );
}

/** Whether a title made by `agentCallTitle` has the command just as it is. */
export function titleSaysCommand(args: Args): boolean {
  return agentWords(args) !== null && args?.command === commandLine(args)?.text;
}

/**
 * The arguments that a title made by `agentCallTitle` leaves to its line.
 * Words that the title could not repeat as they are stay in the line.
 */
export function argumentsBesideTitle(
  args: Record<string, unknown>
): Record<string, unknown> {
  const rest = visibleApprovalArguments(args);
  const words = agentWords(args);
  if (!words) return rest;
  delete rest.command;
  if (words === args.description) delete rest.description;
  return rest;
}
