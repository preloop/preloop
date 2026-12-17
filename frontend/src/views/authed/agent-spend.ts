import { html, type TemplateResult } from 'lit';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import type { ManagedAgentSummary } from '../../types';
import { formatUsd, formatUsdExact } from '../../utils/money';
import {
  getConsoleSnapshotScope,
  removeConsoleSnapshots,
} from '../../utils/console-snapshot';

// Older snapshots dropped the refusal and coverage markers.
export const AGENT_SNAPSHOT_PREFIX = 'agents-list-v2:';

export async function forgetAgentSnapshots(): Promise<void> {
  removeConsoleSnapshots(
    await getConsoleSnapshotScope(),
    AGENT_SNAPSHOT_PREFIX
  );
}

interface SpendFigure {
  amount: number | null;
  complete: boolean;
  text: string;
  title: string;
}

export function agentUsageRead(agent: ManagedAgentSummary): boolean {
  return !agent.is_shared && agent.usage_computed !== false;
}

export function costRefused(agent: ManagedAgentSummary): boolean {
  return (
    !!agent.cost_withheld ||
    !hasPermission(currentConsoleSession()?.permissions, 'view_cost')
  );
}

/** Keep the sort key and subscription arithmetic consistent with the figure. */
export function spendFigure(
  amount: number | null | undefined,
  unpriced?: number | null
): SpendFigure {
  if (unpriced === null || (unpriced ?? 0) > 0) {
    const title =
      unpriced === null
        ? 'Price coverage was not checked'
        : 'Some requests have no price';
    return typeof amount === 'number' && Number.isFinite(amount) && amount > 0
      ? {
          amount,
          complete: false,
          text: amount < 0.01 ? 'Partial' : `≥ ${formatUsd(amount)}`,
          title: `${formatUsdExact(amount)} · ${title}`,
        }
      : unavailable(unpriced === null ? 'Unchecked' : 'Unpriced', title);
  }
  // Old responses omit the coverage field. A numeric zero is still a price.
  if (typeof amount !== 'number' || !Number.isFinite(amount))
    return unavailable('—', 'Spend unavailable');
  return {
    amount,
    complete: true,
    text: formatUsd(amount),
    title: formatUsdExact(amount),
  };
}

function unavailable(text: string, title: string): SpendFigure {
  return { amount: null, complete: false, text, title };
}

export function agentSpend(agent: ManagedAgentSummary): SpendFigure {
  if (agent.is_shared)
    return unavailable('Shared', 'Shared agent without usage');
  if (costRefused(agent)) return unavailable('Withheld', 'Spend is restricted');
  if (!agentUsageRead(agent))
    return unavailable('Not read', 'Usage was not read');
  return spendFigure(agent.estimated_cost, agent.cost_unpriced_requests);
}

export function renderSpend(figure: SpendFigure): TemplateResult {
  return html`<span title=${figure.title}>${figure.text}</span>`;
}
