import { css, html, nothing } from 'lit';
import type { SubscriptionFees } from '../../types';
import { formatCurrencyAmount, formatUsd } from '../../utils/money';
import { isNewConsole } from '../../utils/console-preferences';

/** Keep the same price provenance and missing-price link in both frames. */
export function feeDetails(fees: SubscriptionFees) {
  const count = fees.by_subscription.length;
  const missing = fees.unpriced.length;
  const list = fees.by_subscription.some(
    (row) => row.price_source !== 'manual'
  );
  return html`<div class="fee-detail">
    <span
      >${count} ${count === 1 ? 'subscription' : 'subscriptions'} · plan
      prices${list ? ' · includes list prices' : ''}</span
    >
    ${fees.other_currencies.map((item) => html`<span>${formatCurrencyAmount(item.amount, item.currency)} in separate fees</span>`)}
    ${missing ? html`<a href=${isNewConsole() ? '/console/settings/account/subscriptions' : '/console/settings/subscriptions'}>${missing} ${missing === 1 ? 'subscription has' : 'subscriptions have'} no price</a>` : nothing}
    ${
      count
        ? html`<details>
            <summary>Fees by subscription</summary>
            ${fees.by_subscription.map((row) => html`<div class="fee-line"><span>${row.plan_label || row.provider} · ${row.price_source === 'manual' ? 'entered' : row.price_source === 'list' ? 'list price' : 'mixed prices'}</span><strong>${formatCurrencyAmount(row.amount, row.currency)}</strong></div>`)}
            <p>Daily estimates exclude taxes, discounts and credits.</p>
          </details>`
        : nothing
    }
  </div>`;
}

export function feeComparison(
  estimate: number | null | undefined,
  fees?: SubscriptionFees | null
) {
  return estimate != null && fees && fees.total > 0
    ? html`<div class="fee-detail">
        ${(estimate / fees.total).toFixed(1)} times the fees for this period
      </div>`
    : nothing;
}

export const feeStyles = css`
  .fee-detail {
    display: grid;
    gap: 4px;
    font-size: var(--sl-font-size-small);
    color: var(--sl-color-neutral-700);
    font-weight: 400;
    line-height: 1.55;
    overflow-wrap: anywhere;
  }
  .fee-detail summary {
    cursor: pointer;
    width: fit-content;
  }
  .fee-detail summary,
  .fee-detail a {
    color: var(--sl-color-primary-700);
  }
  .fee-line {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    padding: 6px 0;
    border-bottom: 1px solid var(--sl-color-neutral-200);
    font-variant-numeric: tabular-nums;
  }
  .fee-metrics {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 215px), 1fr));
    gap: var(--sl-spacing-medium);
    margin: var(--sl-spacing-medium) 0;
  }
  .fee-metrics > div {
    min-width: 0;
  }
  .fee-figure {
    display: block;
    font-size: var(--sl-font-size-x-large);
    line-height: 1.6;
    font-weight: 600;
    letter-spacing: -0.02em;
    color: var(--sl-color-neutral-950);
    font-variant-numeric: tabular-nums;
  }
  .fee-toggle {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: var(--sl-font-size-small);
    cursor: pointer;
  }
  .fee-toggle input {
    accent-color: var(--sl-color-primary-600);
  }
  .fee-bar {
    fill: var(--sl-color-success-600);
    pointer-events: none;
  }
`;
