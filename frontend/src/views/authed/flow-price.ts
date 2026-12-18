import { html, nothing, type TemplateResult } from 'lit';
import { formatUsd, formatUsdExact } from '../../utils/money';

/** Never coerce an omitted or withheld estimate to a measured zero. */
export function flowAmount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** Pair a Flow amount with the missing USD prices from the same period. */
export function flowPrice(
  value: number | null | undefined,
  unpriced: number | null | undefined,
  compact = false
): TemplateResult | typeof nothing {
  const amount = flowAmount(value);
  const missing = unpriced ?? 0;
  if (amount === null && !missing) return nothing;
  const coverage = missing
    ? `${missing} request${missing === 1 ? '' : 's'} without a USD price`
    : '';
  if (amount === null) return html`<span title=${coverage}>Unpriced</span>`;

  const exact = formatUsdExact(amount);
  if (missing) {
    return html`<span title=${`${exact} subtotal · ${coverage}`}
      >${formatUsd(amount)} ${compact ? html`<br />` : nothing}subtotal</span
    >`;
  }
  // Older servers omit coverage. Keep the reported amount and its label.
  const title =
    unpriced == null ? `${exact} reported · Price coverage unknown` : exact;
  return html`<span title=${title}
    >${formatUsd(amount)}${compact ? '' : ' est.'}</span
  >`;
}
