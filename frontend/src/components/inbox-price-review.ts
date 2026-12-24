import {
  css,
  html,
  nothing,
  type ReactiveControllerHost,
  type TemplateResult,
} from 'lit';
import { fetchWithAuth, type AttentionDismissal } from '../api';
import { REST_API_PREFIX } from '../api-path';
import type { ConsoleReadCache } from '../console-read-cache';
import { currentConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { AccountGatewayUsageSummaryResponse } from '../types';
import {
  deriveAttentionItems,
  type AttentionUnpricedModel,
} from '../utils/attention';
import { ATTENTION_QUERY } from '../utils/attention-data';
import { formatLocalDateTime, parseUtc } from '../utils/date';

// Account gateway usage returns the busiest groups, including paid requests.
const MODEL_LIMIT = 20;
type Review = TemplateResult | typeof nothing;
type ReviewUsage = Pick<
  AccountGatewayUsageSummaryResponse,
  'period_start' | 'period_end' | 'total_requests' | 'unpriced_requests'
>;
/** What the section shows. `null`: nothing to ask, or no access. */
type SavedReview = {
  usage: ReviewUsage;
  models: AttentionUnpricedModel[];
  covered: number;
} | null;
/** The last answer paints at once on a repeat visit. It offers no decision. */
const REVIEW = { resource: 'console.inbox.prices' } as const;

/** Use the same models-only window as Alerts, with passive, cancellable reads.
 * A missing count or an incomplete dismissal list cannot establish the
 * fingerprint of the shared question. Never reconstruct it from subtotals.
 */
async function readReview(
  signal: AbortSignal,
  isCurrent: () => boolean
): Promise<SavedReview> {
  const now = new Date();
  const query = new URLSearchParams({
    start_date: new Date(
      now.getTime() - ATTENTION_QUERY.usageWindowDays * 86400000
    ).toISOString(),
    include_breakdown: 'true',
    breakdown: 'models',
  });
  const options = {
    signal,
    isCurrent,
    passive: true,
    retryAuth: false,
    cache: 'no-store',
  } as const;
  const response = await fetchWithAuth(
    `${REST_API_PREFIX}/account/gateway-usage/summary?${query}`,
    options
  );
  if (response.status === 401 || response.status === 403) return null;
  if (!response.ok) throw new Error('Usage unavailable');
  const usageSummary: AccountGatewayUsageSummaryResponse =
    await response.json();
  if (!isCurrent()) return null;
  const covered = checkedCoverage(usageSummary);
  const groups = usageSummary.usage_by_model;
  if (groups.every((group) => group.zero_priced_request_count === 0))
    return null;

  const active = await fetchWithAuth(
    REST_API_PREFIX + '/attention/dismissals',
    options
  );
  if (!active.ok) throw new Error('Dismissals unavailable');
  const {
    items: dismissals,
    total,
  }: { items: AttentionDismissal[]; total: number } = await active.json();
  if (!isCurrent()) return null;
  if (
    !Array.isArray(dismissals) ||
    dismissals.length !== total ||
    dismissals.some(
      (row) =>
        typeof row.item_id !== 'string' ||
        typeof row.fingerprint !== 'string' ||
        (row.snooze_until != null && parseUtc(row.snooze_until) === null)
    )
  )
    throw new Error('Incomplete dismissals');

  const { items } = deriveAttentionItems({ usageSummary, dismissals, now });
  const models = items.find((item) => item.id === 'pricing:zero-priced')
    ?.evidence?.zeroPricedModels;
  if (!models?.length) return null;

  const { period_start, period_end, total_requests, unpriced_requests } =
    usageSummary;
  return {
    usage: { period_start, period_end, total_requests, unpriced_requests },
    models,
    covered,
  };
}

/** Check the whole returned set before deriving its shared fingerprint. */
function checkedCoverage(
  usageSummary: AccountGatewayUsageSummaryResponse
): number {
  const {
    usage_by_model: groups,
    period_start,
    period_end,
    total_requests,
    unpriced_requests,
    estimated_cost,
  } = usageSummary;
  const start = parseUtc(period_start);
  const end = parseUtc(period_end);
  if (
    start === null ||
    end === null ||
    start >= end ||
    !Number.isFinite(estimated_cost) ||
    !Number.isSafeInteger(total_requests) ||
    total_requests < 0 ||
    (unpriced_requests != null &&
      (!Number.isSafeInteger(unpriced_requests) ||
        unpriced_requests < 0 ||
        unpriced_requests > total_requests)) ||
    !Array.isArray(groups) ||
    groups.length > MODEL_LIMIT ||
    groups.some(
      ({ request_count, estimated_cost, zero_priced_request_count: count }) =>
        !Number.isFinite(estimated_cost) ||
        !Number.isSafeInteger(request_count) ||
        request_count < 1 ||
        count == null ||
        !Number.isSafeInteger(count) ||
        count < 0 ||
        count > request_count
    )
  )
    throw new Error('Incomplete usage');
  const covered = groups.reduce((sum, group) => sum + group.request_count, 0);
  if (covered > total_requests || (!covered && total_requests))
    throw new Error('Inconsistent coverage');
  return covered;
}

function renderReview(review: SavedReview): Review {
  if (!review) return nothing;
  const {
    usage: { period_start, period_end, total_requests, unpriced_requests },
    models,
    covered,
  } = review;
  const count = models.reduce((sum, model) => sum + model.requests, 0);
  const rows = models.map(
    ({ alias, provider, requests }) => html`
      <li>
        <span>
          ${alias}
          ${provider && provider !== alias ? html`<span class="provider">${provider}</span>` : nothing}
        </span>
        <strong>${requestCount(requests)}</strong>
      </li>
    `
  );
  return html`<section class="price-review" aria-label="Recorded costs">
    <div>
      <h2>${requestCount(count)} recorded $0. Is that expected?</h2>
      Account usage ·
      <time datetime=${period_start}>${formatLocalDateTime(period_start)}</time>
      – <time datetime=${period_end}>${formatLocalDateTime(period_end)}</time>
      ${
        covered < total_requests
          ? html`<div>
              Partial view · ${covered.toLocaleString()} of
              ${requestCount(total_requests)} across up to ${MODEL_LIMIT} of the
              busiest model groups.
            </div>`
          : nothing
      }
    </div>
    <a href="/console/spend?panel=pricing">Review prices in Spend</a>
    <div class="price-evidence">
      <ul>
        ${rows.slice(0, 3)}
      </ul>
      ${
        rows.length > 3
          ? html`<details>
              <summary>
                ${rows.length - 3} more
                ${rows.length === 4 ? 'model group' : 'model groups'}
              </summary>
              <ul>
                ${rows.slice(3)}
              </ul>
            </details>`
          : nothing
      }
      A $0 cost can be valid. These counts include only requests that used
      tokens. They exclude subscription-covered requests and client
      cancellations (HTTP 499).
      ${
        unpriced_requests
          ? html`<div>
              Partial spend · ${unpriced_requests.toLocaleString()} unpriced
              ${unpriced_requests === 1 ? 'request' : 'requests'} in this
              period, counted separately.
            </div>`
          : nothing
      }
    </div>
  </section>`;
}

function requestCount(count: number): string {
  return `${count.toLocaleString()} ${count === 1 ? 'request' : 'requests'}`;
}

/** Read-only context outside the routed list, its counts and its actions. */
export class InboxPriceReview {
  private cache?: ConsoleReadCache;
  private request?: AbortController;
  private content: Review = nothing;

  constructor(
    private host: ReactiveControllerHost,
    private activeCache: () => ConsoleReadCache | undefined
  ) {
    host.addController(this);
  }

  private scope(): ConsoleReadCache | undefined {
    const session = currentConsoleSession();
    return session?.enabled &&
      session.cache === this.activeCache() &&
      session.permissions !== undefined &&
      hasPermission(session.permissions, 'view_cost')
      ? session.cache
      : undefined;
  }

  hostUpdate(): void {
    const cache = this.scope();
    if (cache === this.cache) return;
    this.clear();
    this.cache = cache;
    if (cache) void this.load();
  }

  hostDisconnected(): void {
    this.clear();
  }

  private clear(): void {
    this.request?.abort();
    this.cache = undefined;
    this.content = nothing;
  }

  private async load(): Promise<void> {
    const cache = this.cache!;
    const { signal } = (this.request = new AbortController());
    const isCurrent = (): boolean =>
      !signal.aborted && this.cache === this.scope();
    const { hit, refresh } = cache.read<SavedReview>(
      REVIEW,
      (shared) => readReview(shared, () => !shared.aborted && !cache.disposed),
      signal
    );
    this.content = hit
      ? renderReview(hit.value)
      : html`<div class="price-review" role="status" aria-busy="true">
          Checking recorded costs…
        </div>`;
    try {
      const review = await refresh;
      if (!isCurrent()) return;
      this.content = renderReview(review);
    } catch {
      // The last answer names its own period, so it stays readable.
      if (!isCurrent() || hit?.value) return;
      this.content = html`<div class="price-review" role="status">
        Could not check recorded costs.
      </div>`;
    }
    this.host.requestUpdate();
  }

  render(): Review {
    return this.content;
  }
}

export const priceReviewStyles = css`
  .price-review {
    margin-top: var(--sl-spacing-medium);
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    column-gap: var(--sl-spacing-medium);
    padding: var(--sl-spacing-medium);
    border-radius: var(--sl-border-radius-large);
    border: var(--console-card-border);
    box-shadow: var(--console-card-shadow);
    background: var(--console-surface);
    color: var(--console-help-color);
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
  }
  .price-evidence {
    grid-column: 1 / -1;
  }
  .price-review time {
    display: inline-block;
  }
  .price-review h2 {
    margin: 0 0 var(--sl-spacing-2x-small);
    font-size: var(--console-text-card-title);
    color: var(--console-body-color);
  }
  .price-review a,
  .price-review summary {
    color: var(--console-link-color);
    min-height: 44px;
    line-height: 44px;
    cursor: pointer;
  }
  .price-review ul {
    padding: 0;
    margin: var(--sl-spacing-small) 0;
  }
  .price-review li {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--sl-spacing-small);
    border-top: 1px solid var(--console-hairline);
    padding-block: var(--sl-spacing-x-small);
    color: var(--console-body-color);
    font-size: var(--console-text-body);
  }
  .price-review strong {
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
  }
  .price-review .provider {
    color: var(--console-help-color);
  }
  @media (min-width: 768px) {
    .price-review .provider::before {
      content: '· ';
    }
  }
  @media (max-width: 767px) {
    .price-review {
      grid-template-columns: minmax(0, 1fr);
    }
    .price-review a {
      order: 1;
      justify-self: start;
      margin-bottom: calc(-1 * var(--sl-spacing-small));
    }
    .price-review .provider {
      display: block;
      font-size: var(--console-text-meta);
    }
  }
`;
