import type { ConsoleReadCache } from '../../console-read-cache';
import { currentConsoleSession } from '../../console-session';
import { hasPermission } from '../../permissions';
import { formatUsd } from '../../utils/money';

interface Metering {
  cost_withheld?: boolean;
  cost_is_known?: boolean;
  estimated_cost?: number | null;
  unpriced_requests?: number;
  unpriced?: boolean;
  cost_per_review?: number | null;
  review_runs?: number | null;
}

interface CurrentAmounts {
  amount?: number;
  review?: number;
  excerpt?: string;
}

function measured(value: number | null | undefined): number | undefined {
  return typeof value === 'number' && Number.isFinite(value)
    ? value
    : undefined;
}

function veto(source: object): boolean {
  return 'cost_withheld' in source && source.cost_withheld === true;
}

/**
 * One detail refresh, shared by its recent cases and both activity lists.
 * A later refusal wins over earlier pages, even if the profile still grants
 * access. The frame cache only ever receives the nonmonetary projections.
 */
export class ModelDetailSpend {
  private refused = false;
  private values = new WeakMap<object, CurrentAmounts>();

  constructor(
    private cache: ConsoleReadCache,
    private changed: () => void
  ) {}

  get withheld(): boolean {
    const session = currentConsoleSession();
    return (
      this.refused ||
      session?.cache !== this.cache ||
      !hasPermission(session.permissions, 'view_cost')
    );
  }

  observe(envelope: object, rows: readonly object[] = []): void {
    if (!this.refused && (this.withheld || veto(envelope) || rows.some(veto))) {
      this.refused = true;
      this.values = new WeakMap();
      this.changed();
    }
  }

  /** A server without a visibility decision cannot confirm account policy. */
  record(key: object, row: Metering, envelope: object, excerpt?: string): void {
    if (this.withheld || row.cost_is_known === false || row.unpriced) return;
    if (
      row.cost_withheld !== false &&
      !('cost_withheld' in envelope && envelope.cost_withheld === false)
    )
      return;
    const amount = row.unpriced_requests
      ? undefined
      : measured(row.estimated_cost);
    // Reviews cover a distinct subset of calls with their own price coverage.
    const review = row.review_runs ? measured(row.cost_per_review) : undefined;
    this.values.set(key, {
      amount,
      review,
      excerpt: amount == null ? undefined : excerpt,
    });
  }

  get(key: object): CurrentAmounts | undefined {
    return this.withheld ? undefined : this.values.get(key);
  }

  label(key: object, unpriced?: boolean): string {
    if (unpriced) return 'Unpriced';
    if (this.withheld) return 'Withheld';
    const value = this.get(key)?.amount;
    return value == null ? 'Unknown' : formatUsd(value) + ' est.';
  }
}
