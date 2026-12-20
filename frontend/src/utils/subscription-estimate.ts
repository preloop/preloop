import { html, nothing, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/tooltip/tooltip.js';
import type { SubscriptionUsageSummary } from '../types';
import { formatUsd, formatUsdExact } from './money';

/**
 * "Without subscriptions": what an agent's spend would have been had its
 * subscription-routed requests been billed at pay-per-use API prices, i.e.
 * the metered spend plus the API-equivalent cost of those requests (D-05).
 *
 * It is an estimate, never a bill, and it follows the Cost page's coverage
 * semantics (#1401): a subscription request without an API-equivalent
 * figure is not counted as $0. When only some requests carry one the sum is
 * a lower bound ("at least"); when none do there is no estimate at all.
 */
export interface SubscriptionEstimate {
  /** Metered spend plus the covered API-equivalent cost; null: no estimate. */
  value: number | null;
  /** True when some subscription requests carry no API-equivalent figure. */
  partial: boolean;
  /** The figure as a cell shows it: "$4.20", "at least $4.20", "No estimate". */
  text: string;
  /** The sentence behind the figure, for a `title`. */
  title: string;
}

const plural = (count: number, noun: string) =>
  `${count.toLocaleString('en-US')} ${noun}${count === 1 ? '' : 's'}`;

export function subscriptionEstimate(
  spend: number | null | undefined,
  block: SubscriptionUsageSummary | null | undefined
): SubscriptionEstimate {
  const metered = Number(spend) || 0;
  if (!block?.request_count)
    return {
      value: metered,
      partial: false,
      text: formatUsd(metered),
      title: 'No subscription requests: the same as the metered spend',
    };
  const requests = block.request_count;
  const covered = block.covered_requests ?? 0;
  if (!covered)
    return {
      value: null,
      partial: true,
      text: 'No estimate',
      title: `None of ${plural(requests, 'subscription request')} carries an API-equivalent price, so there is no estimate`,
    };
  const value = metered + (block.api_equivalent_cost || 0);
  const partial = covered < requests;
  const basis = `Estimate, not a bill: metered spend ${formatUsdExact(metered)} plus the API-equivalent cost of ${partial ? `${covered.toLocaleString('en-US')} of ` : ''}${plural(requests, 'subscription request')}`;
  return {
    value,
    partial,
    text: partial ? `at least ${formatUsd(value)}` : formatUsd(value),
    title: partial
      ? `${basis}. The rest carry no API-equivalent price, so the real figure is higher.`
      : `${basis}.`,
  };
}

/** The "without subscriptions" figure as one short line. */
export function withoutSubscriptionsFigure(
  estimate: SubscriptionEstimate
): string {
  if (estimate.value === null) return 'Unknown without subscriptions';
  return `${estimate.partial ? '≥ ' : ''}${formatUsd(estimate.value)} without subscriptions`;
}

export interface DeferredEstimate {
  source: object;
  state: 'idle' | 'refreshing' | 'loading' | 'failed';
  load: () => void;
}

/**
 * A spend figure in a table cell, with the without-subscriptions fact on a
 * tooltip instead of a second line. Only an agent (or person) with
 * subscription traffic gets the affordance: a chrome-less button with a
 * dotted underline that hover, keyboard focus and a tap all open, and Esc
 * closes. The tooltip reads the exact spend, the figure without
 * subscriptions and the coverage sentence; the button's accessible name
 * carries the same text, and its `title` is the no-JS fallback. Without
 * subscription traffic the figure renders plain, with the exact spend in
 * its `title`.
 */
export function renderWithoutSubscriptionsTooltip(
  cost: number | null | undefined,
  estimate: SubscriptionEstimate | null | undefined,
  subscription: SubscriptionUsageSummary | number | null | undefined,
  deferred?: DeferredEstimate
): TemplateResult {
  const requests =
    typeof subscription === 'number'
      ? subscription
      : (subscription?.request_count ?? 0);
  const exact = formatUsdExact(cost);
  if ((!estimate && !deferred) || !requests)
    return html`<span class="cost-figure" title=${exact}
      >${formatUsd(cost)}</span
    >`;
  const figure = estimate
    ? withoutSubscriptionsFigure(estimate)
    : deferred?.state === 'failed'
      ? 'Estimate unavailable. Reopen to retry.'
      : 'Loading estimate without subscriptions…';
  const sentence = estimate
    ? `${exact}. ${figure}. ${estimate.title}`
    : `${exact}. ${figure}`;
  return html`<sl-tooltip
    class="cost-tooltip"
    trigger="hover focus click"
    ?data-deferred=${!estimate}
    @sl-show=${!estimate ? deferred?.load : nothing}
    placement="top"
    hoist
    @keydown=${(event: KeyboardEvent) => {
      const tooltip = event.currentTarget as HTMLElement & {
        open: boolean;
        hide(): Promise<void>;
      };
      if (event.key === 'Escape' && tooltip.open) {
        event.stopPropagation();
        void tooltip.hide();
      }
    }}
  >
    <div slot="content" class="cost-tooltip-content" aria-live="polite">
      <div>${exact}</div>
      <div>${figure}</div>
      <div>${estimate?.title}</div>
    </div>
    <button
      type="button"
      class="cost-trigger"
      aria-label=${sentence}
      title=${sentence}
      style="border:0;padding:0;background:none;color:inherit;font:inherit;cursor:help;text-decoration:underline dotted;text-underline-offset:3px;text-decoration-color:var(--sl-color-neutral-500)"
    >
      ${formatUsd(cost)}
    </button>
  </sl-tooltip>`;
}

/**
 * The estimate as a muted second line under a spend figure, for an agent
 * with subscription traffic; nothing otherwise (the figure would only repeat
 * the spend). The full sentence, coverage included, is in its `title`.
 */
export function renderWithoutSubscriptionsLine(
  estimate: SubscriptionEstimate | null | undefined,
  subscription: SubscriptionUsageSummary | number | null | undefined
): TemplateResult | typeof nothing {
  const requests =
    typeof subscription === 'number'
      ? subscription
      : (subscription?.request_count ?? 0);
  if (!estimate || !requests) return nothing;
  // Compact for a table cell: the "$ est." header already says estimate,
  // and the disclosure makes the full sentence and coverage available on touch.
  const text =
    estimate.value === null
      ? 'w/o subs. unknown'
      : `${estimate.partial ? '≥ ' : ''}${formatUsd(estimate.value)} w/o subs.`;
  return html`<details
    class="without-subscriptions"
    data-testid="without-subscriptions"
    title=${`Without subscriptions. ${estimate.title}`}
    style="display:block;color:var(--sl-color-neutral-600);font-size:var(--console-text-meta, 12px);white-space:normal"
  >
    <summary style="cursor:pointer">${text}</summary>
    <span>${estimate.title}</span>
  </details>`;
}

/**
 * Several agents' subscription blocks as one, for a person's agents: the
 * request, token and covered counts and the covered API-equivalent cost add
 * up, and coverage is recomputed over the sum. Null when none has any.
 */
export function combineSubscriptionUsage(
  blocks: readonly (SubscriptionUsageSummary | null | undefined)[]
): SubscriptionUsageSummary | null {
  const present = blocks.filter((block): block is SubscriptionUsageSummary =>
    Boolean(block?.request_count)
  );
  if (!present.length) return null;
  const sum = (pick: (block: SubscriptionUsageSummary) => number) =>
    present.reduce((total, block) => total + (pick(block) || 0), 0);
  const requests = sum((block) => block.request_count);
  const covered = sum((block) => block.covered_requests);
  return {
    request_count: requests,
    prompt_tokens: sum((block) => block.prompt_tokens),
    completion_tokens: sum((block) => block.completion_tokens),
    total_tokens: sum((block) => block.total_tokens),
    api_equivalent_cost: sum((block) => block.api_equivalent_cost),
    api_equivalent_cost_is_estimate: true,
    covered_requests: covered,
    coverage: covered / requests,
    billed: null,
    billed_available: false,
  };
}
