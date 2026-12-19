import { html } from 'lit';
import { getUserProfile, hasPermission } from '../api';
import { formatUsd, formatUsdExact } from './money';

/** Old model replies have no cost marker. The signed-in profile still applies. */
export async function canReadModelSpend(): Promise<boolean> {
  try {
    const profile = await getUserProfile();
    return !!profile && hasPermission(profile.permissions, 'view_cost');
  } catch {
    return false;
  }
}

export function modelSpendRefused(
  response: { cost_withheld?: boolean },
  rows: readonly { cost_withheld?: boolean }[]
): boolean {
  return !!response.cost_withheld || rows.some((row) => row.cost_withheld);
}

/** Older breakdowns return a subtotal even when a receipt has no price. */
export function knownModelSpend(row?: {
  estimated_cost: number | null;
  unpriced_request_count?: number;
}): number | null {
  if (!row || (row.unpriced_request_count ?? 0) > 0) return null;
  return row.estimated_cost ?? null;
}

/** Snapshot usage counters, never a previous authorization to show spend. */
export function withoutModelSpend<T extends { estimated_cost: number | null }>(
  row: T
) {
  return { ...row, estimated_cost: null };
}

export function renderModelSpend(
  amount: number | null | undefined,
  withheld: boolean,
  estimate = false
) {
  if (withheld || !Number.isFinite(amount)) {
    const reason = withheld ? 'Spend withheld' : 'Spend unavailable';
    return html`<span title=${reason} aria-label=${reason}>—</span>`;
  }
  return html`<span title=${formatUsdExact(amount)}>${formatUsd(amount)}</span
    >${estimate ? ' est.' : ''}`;
}
