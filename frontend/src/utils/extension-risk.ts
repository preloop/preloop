/** What a risk check says about a waiting extension, in the same words everywhere. */
import type { InboxRow } from '../console-inbox-item';
import type { RiskOverview } from '../extension-risk-api';
import { evidenceOf } from './extension-step';

/** The check of one version as the list carries it: fixed words, no quotes. */
export interface RiskCheck {
  status: 'unchecked' | 'waiting' | 'running' | 'done' | 'failed';
  risk: 'none' | 'look' | 'high' | null;
  coverage: 'full' | 'partial' | 'none' | null;
  categories: string[];
  model: string | null;
  checked_at: string | null;
  /** Why there is no result, in plain words. */
  failure: string | null;
  /** All of the text was read and no risk was found. */
  clear: boolean;
  /** A hook whose whole command is one Preloop writes. No model checks it. */
  own?: boolean;
}

/** The kinds of finding, as the end of "it ...". */
const WORDS: Record<string, string> = {
  sends_data: 'sends data out',
  reads_secrets: 'reads secrets or other files',
  runs_hidden_code: 'runs downloaded or hidden code',
  changes_agent: 'changes agent settings',
  hides_from_person: 'hides instructions from you',
  destructive: 'runs destructive commands',
  addresses_check: 'tries to influence this check',
};

export type RiskTone = 'high' | 'look' | 'partial' | 'clear' | 'open' | 'own';

export const checkOf = (row: InboxRow): RiskCheck | undefined =>
  row.kind === 'discoveries' ? evidenceOf(row).check : undefined;

/** Whether a person has to look at it before anything is approved. */
export function needsLook(row: InboxRow): boolean {
  const risk = checkOf(row)?.risk;
  return risk === 'high' || risk === 'look';
}

/**
 * Whether the row opens before it can be approved: a check found a risk, has
 * not finished, or did not read everything.
 */
export function opensFirst(row: InboxRow): boolean {
  const check = checkOf(row);
  return !!check && check.status !== 'unchecked' && !check.clear;
}

/** What was found, named. Empty when nothing was. */
export function foundWords(check: RiskCheck): string {
  return check.categories
    .map((code) => WORDS[code])
    .filter(Boolean)
    .join(', ');
}

const by = (check: RiskCheck): string => check.model || 'the model';

/** The result in one short line. Undefined before a check. Never "safe". */
export function riskLine(
  row: InboxRow
): { tone: RiskTone; text: string; verdict?: string } | undefined {
  return checkLine(checkOf(row));
}

export function checkLine(
  check?: RiskCheck
): { tone: RiskTone; text: string; verdict?: string } | undefined {
  if (check?.own) return { tone: 'own', text: 'Preloop’s own hook' };
  if (!check || check.status === 'unchecked') return undefined;
  if (check.status === 'waiting' || check.status === 'running')
    return {
      tone: 'open',
      text: check.status === 'waiting' ? 'Waits for its check' : 'Checking',
    };
  if (check.status === 'failed')
    return {
      tone: 'partial',
      text: `Could not check${check.failure ? `: ${check.failure}` : ''}`,
    };
  if (check.risk === 'high' || check.risk === 'look') {
    const found = foundWords(check);
    const said = check.risk === 'high' ? 'High risk' : 'Look closer';
    return {
      tone: check.risk,
      text: found ? `${said}: ${found}` : said,
      verdict: said,
    };
  }
  if (check.clear)
    return { tone: 'clear', text: `No risk found by ${by(check)}` };
  return check.coverage === 'none'
    ? { tone: 'partial', text: 'Could not check: nothing could be read' }
    : {
        tone: 'partial',
        text: `Partly checked: some of it was not read. No risk found by ${by(check)} in the rest`,
      };
}

const dollars = new Intl.NumberFormat(undefined, {
  style: 'currency',
  currency: 'USD',
});

/** What checking everything that is left costs, as far as it is known. */
export function costWords(
  overview: Pick<
    RiskOverview,
    'input_tokens' | 'output_tokens' | 'cost_usd' | 'included_model'
  >
): string {
  const tokens = overview.input_tokens + overview.output_tokens;
  const size = `About ${Number(tokens.toPrecision(2)).toLocaleString()} tokens`;
  const cost =
    overview.cost_usd === null
      ? 'price not known'
      : overview.cost_usd === 0
        ? '$0.00'
        : overview.cost_usd < 0.01
          ? 'less than $0.01'
          : `about ${dollars.format(overview.cost_usd)}`;
  return `${size}, ${cost}${overview.included_model ? ' from your plan’s model allowance' : ''}`;
}
