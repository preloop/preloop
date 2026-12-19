import { css, html, nothing } from 'lit';
import {
  currentUserProfile,
  hasConsoleIdentity,
  onApiCachesInvalidated,
  onUserProfileRead,
} from '../api';
import {
  currentConsoleSession,
  matchesConsoleReader,
} from '../console-session';
import { INBOX_CHANGED_EVENT } from '../console-inbox-item';
import { hasPermission } from '../permissions';
import {
  dismissPriceGap,
  PRICE_GAP_PAGE,
  PriceGapError,
  readPriceGaps,
  restorePriceGap,
  type PriceGap,
} from '../price-gap-api';
import type {
  AccountGatewayUsageSummaryResponse,
  GatewayUsageByModel,
} from '../types';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';
import { formatLocalDateTime, parseUtc } from '../utils/date';

interface PriceViewer {
  key: string;
  cost: boolean;
  edit: boolean;
}

/** Classic can run without a preferences session. Still require its own profile. */
function viewer(): PriceViewer | undefined {
  const profile = currentUserProfile();
  if (!hasConsoleIdentity(profile) || !matchesConsoleReader(profile)) return;
  const session = currentConsoleSession();
  const can = (grant: string): boolean =>
    hasPermission(profile.permissions, grant) &&
    (!session || hasPermission(session.permissions, grant));
  return {
    key: JSON.stringify([
      getConsoleReaderIdentity(),
      profile.account_id,
      profile.id,
      profile.person_id,
      profile.permissions?.slice().sort(),
      session?.permissions?.slice().sort(),
      session?.cache.scope,
    ]),
    cost: can('view_cost'),
    edit: can('view_ai_models') && can('edit_ai_models'),
  };
}

const causes = {
  unavailable:
    'The model used for these requests is unavailable to you. Past estimates cannot be updated here.',
  id_absent:
    'These requests have no model ID and no matching model you can open. Past estimates cannot be updated here.',
  ambiguous:
    'Several providers or models share this alias. A price cannot be matched reliably.',
  retired: 'This model is retired.',
  disabled: 'The gateway for this model is off.',
  renamed: 'This model now uses a different alias.',
  built_in: 'An instance administrator manages this built-in model’s price.',
  priced_since: 'This model now has a price. These requests predate it.',
  unknown_price: 'No price was recorded for these requests.',
};

/** The gap covers all history for an alias. Classic shows only the recent window. */
function matches(
  gap: PriceGap,
  rows: GatewayUsageByModel[],
  summary: AccountGatewayUsageSummaryResponse
): boolean {
  const first = parseUtc(gap.first_at);
  const last = parseUtc(gap.last_at);
  const start = parseUtc(summary.period_start);
  const end = parseUtc(summary.period_end);
  if (
    first === null ||
    last === null ||
    start === null ||
    end === null ||
    first > last ||
    last < start ||
    last > end ||
    gap.id !== 'price:' + gap.model_alias ||
    typeof gap.dismissed !== 'boolean' ||
    typeof gap.fingerprint !== 'string' ||
    !gap.fingerprint.trim() ||
    gap.fingerprint.length > 64 ||
    !Object.prototype.hasOwnProperty.call(causes, gap.cause) ||
    typeof gap.editor?.available !== 'boolean' ||
    !Array.isArray(gap.providers) ||
    !Number.isSafeInteger(gap.requests)
  )
    return false;

  if (
    gap.editor.available &&
    (['unavailable', 'id_absent', 'ambiguous', 'built_in'].includes(
      gap.cause
    ) ||
      typeof gap.ai_model_id !== 'string' ||
      !gap.ai_model_id.trim() ||
      gap.editor.ai_model_id !== gap.ai_model_id ||
      gap.providers.length !== 1)
  )
    return false;

  let count = 0;
  let latest = 0;
  let mixed = false;
  for (const row of rows) {
    const unpriced = row.unpriced_request_count!;
    if (
      unpriced > row.request_count ||
      (row.provider_name && !gap.providers.includes(row.provider_name)) ||
      (row.ai_model_id && gap.cause === 'id_absent') ||
      (row.ai_model_id &&
        gap.ai_model_id &&
        row.ai_model_id !== gap.ai_model_id) ||
      (gap.editor.available &&
        (!row.provider_name || row.ai_model_id !== gap.ai_model_id))
    )
      return false;
    count += unpriced;
    latest = Math.max(latest, parseUtc(row.last_request_at) ?? 0);
    mixed ||= unpriced < row.request_count;
  }
  // Last request includes priced traffic too. Only an entirely unpriced
  // group must end at exactly the same instant as its gap.
  if (latest && (last > latest || (!mixed && last !== latest))) return false;
  return first < start ? gap.requests > count : gap.requests === count;
}

/** One bounded exact-alias read. Unanswered rows remain aggregate evidence. */
async function diagnose(
  summary: AccountGatewayUsageSummaryResponse,
  signal: AbortSignal,
  read: typeof readPriceGaps
): Promise<{ gaps: Map<string, PriceGap>; limited: boolean }> {
  const result = { gaps: new Map<string, PriceGap>(), limited: false };
  const groups = new Map<string, GatewayUsageByModel[]>();
  let bytes = 0;
  for (const row of summary.usage_by_model ?? []) {
    const alias = row.model_alias;
    if (
      !alias ||
      !Number.isSafeInteger(row.unpriced_request_count) ||
      (row.unpriced_request_count ?? 0) <= 0
    )
      continue;
    if (!groups.has(alias)) {
      if (alias.includes('\0') || [...alias].length > 255) continue;
      const field = new URLSearchParams({ alias });
      const size = field.toString().length + 1;
      // Leave space for the request path, include_dismissed and HTTP version.
      if (field.get('alias') !== alias) continue;
      if (groups.size === PRICE_GAP_PAGE || bytes + size > 3900) {
        result.limited = true;
        continue;
      }
      bytes += size;
      groups.set(alias, []);
    }
    groups.get(alias)!.push(row);
  }
  if (!groups.size) return result;
  const page = await read({
    aliases: [...groups.keys()],
    includeDismissed: true,
    signal,
  });
  if (
    !page.complete ||
    page.total !== page.items.length ||
    page.items.length > groups.size
  )
    return result;
  const seen = new Set<string>();
  for (const gap of page.items) {
    const rows = groups.get(gap.model_alias);
    if (!rows || seen.has(gap.model_alias))
      return { ...result, gaps: new Map() };
    seen.add(gap.model_alias);
    if (matches(gap, rows, summary)) result.gaps.set(gap.model_alias, gap);
  }
  return result;
}

function changed(): void {
  currentConsoleSession()?.cache.invalidate(
    'console.inbox',
    'console.inbox.count',
    'console.home.inbox'
  );
  window.dispatchEvent(new Event(INBOX_CHANGED_EVENT));
}

export const priceAdviceStyles = css`
  .personal-prices {
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
    margin-block: var(--sl-spacing-small);
    line-height: var(--sl-line-height-normal);
    color: var(--console-meta-color);
  }
  .personal-prices summary {
    cursor: pointer;
    color: var(--sl-color-neutral-900);
    margin-bottom: var(--sl-spacing-x-small);
  }
  .personal-prices .price-recovery {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-small);
    margin-top: var(--sl-spacing-x-small);
  }
  .personal-prices .price-recovery sl-button {
    flex: none;
  }
  .personal-prices [role='alert'] {
    color: var(--sl-color-danger-700);
  }
`;

/** Ephemeral personal projection shared by Classic Overview and Alerts. */
export class ClassicPrices {
  gaps = new Map<string, PriceGap>();
  limited = false;
  private reader?: PriceViewer;
  private read?: AbortController;
  private unsubscribe?: () => void;
  private busy = false;
  private receipt = '';
  private message = '';

  constructor(
    private readonly update: () => void,
    private readonly revoke: () => void,
    private readonly api = {
      viewer,
      readPriceGaps,
      dismissPriceGap,
      restorePriceGap,
      changed,
    }
  ) {}

  /** Capture the reader before the aggregate is requested, even without a shell. */
  watch(): () => boolean {
    this.unsubscribe?.();
    const cache = currentConsoleSession()?.cache;
    const login = getConsoleReaderIdentity();
    let live = true;
    const current = (): boolean =>
      live &&
      login === getConsoleReaderIdentity() &&
      cache === currentConsoleSession()?.cache;
    const reset = (): void => this.reset();
    const stop = onApiCachesInvalidated(reset);
    const dispose = cache?.onDispose(reset);
    const profile = onUserProfileRead(() => {
      if (this.reader && this.reader.key !== this.api.viewer()?.key) reset();
    });
    this.unsubscribe = () => {
      live = false;
      stop();
      dispose?.();
      profile();
    };
    return current;
  }

  private reset(): void {
    this.clear();
    this.revoke();
  }

  clear(): void {
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.read?.abort();
    this.read = undefined;
    this.reader = undefined;
    this.busy = false;
    this.receipt = this.message = '';
    this.gaps = new Map();
    this.limited = false;
  }

  /** A failed diagnosis never removes the underlying usage or implies deletion. */
  async load(
    summary: AccountGatewayUsageSummaryResponse | null | undefined
  ): Promise<void> {
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    const reader = (this.reader = this.api.viewer());
    this.gaps = new Map();
    this.limited = false;
    this.busy = false;
    this.receipt = this.message = '';
    if (
      !reader?.cost ||
      !summary?.unpriced_requests ||
      !Number.isSafeInteger(summary.unpriced_requests) ||
      summary.unpriced_requests < 0 ||
      summary.unpriced_requests > summary.total_requests
    )
      return;
    try {
      const { gaps, limited } = await diagnose(
        summary,
        signal,
        this.api.readPriceGaps
      );
      if (signal.aborted) return;
      if (reader.key !== this.api.viewer()?.key) return this.reset();
      this.gaps = gaps;
      this.limited = limited;
      this.update();
    } catch {
      // Old servers, denied reads and malformed replies leave only the rollup.
    }
  }

  get denied(): boolean {
    const session = currentConsoleSession();
    return (
      this.reader?.cost === false ||
      !hasPermission(currentUserProfile()?.permissions, 'view_cost') ||
      (!!session && !hasPermission(session.permissions, 'view_cost'))
    );
  }

  private async change(gap: PriceGap): Promise<void> {
    const read = this.read;
    const current = (): boolean => {
      if (
        !read ||
        read.signal.aborted ||
        this.gaps.get(gap.model_alias) !== gap
      )
        return false;
      if (this.reader?.cost && this.reader.key === this.api.viewer()?.key)
        return true;
      this.reset();
      return false;
    };
    if (this.busy || !current()) return;
    this.busy = true;
    this.message = '';
    this.update();
    try {
      if (gap.dismissed) await this.api.restorePriceGap(gap.id);
      else
        await this.api.dismissPriceGap({
          id: gap.id,
          fingerprint: gap.fingerprint,
          last_at: gap.last_at,
        });
      if (!current()) return;
      this.gaps = new Map(this.gaps).set(gap.model_alias, {
        ...gap,
        dismissed: !gap.dismissed,
      });
      this.receipt = gap.dismissed ? '' : gap.id;
      this.api.changed();
    } catch (error) {
      if (!current()) return;
      this.message =
        error instanceof PriceGapError && error.status === 409
          ? 'This price gap changed. Refresh to review it again.'
          : 'Could not confirm the change. Refresh to check your notices.';
      this.receipt = '';
      this.gaps = new Map();
      this.limited = false;
    } finally {
      if (this.read === read) {
        this.busy = false;
        this.update();
      }
    }
  }

  editor(gap?: PriceGap): unknown {
    const id = gap?.editor.ai_model_id;
    if (!gap?.editor.available || !id || !this.reader?.edit) return nothing;
    return html`<a
      href=${'/console/ai-models/' + encodeURIComponent(id) + '?pricing=edit'}
      >${gap.cause === 'priced_since' ? 'Review price' : 'Set price'}</a
    >`;
  }

  advice(gap: PriceGap, compact = false): unknown {
    return html`${compact ? this.editor(gap) : causes[gap.cause]}
      <sl-button
        size="small"
        variant="text"
        aria-label=${'Dismiss for me · ' + gap.model_alias}
        ?disabled=${this.busy}
        @click=${() => void this.change(gap)}
        >Dismiss for me</sl-button
      >`;
  }

  recovery(): unknown {
    const hidden = [...this.gaps.values()].filter((gap) => gap.dismissed);
    const receipt = hidden.find((gap) => gap.id === this.receipt);
    const saved = hidden.filter((gap) => gap !== receipt);
    if (!hidden.length && !this.message) return nothing;
    return html`<div class="personal-prices">
      ${this.message ? html`<div role="alert">${this.message}</div>` : nothing}
      ${
        receipt
          ? html`<div role="status" class="price-recovery">
              <span
                >Dismissed for you · ${receipt.model_alias}. Others still see
                it. Usage totals stay the same.</span
              >
              <sl-button
                size="small"
                ?disabled=${this.busy}
                @click=${() => void this.change(receipt)}
                >Undo</sl-button
              >
            </div>`
          : nothing
      }
      ${
        saved.length
          ? html`<details>
              <summary>Dismissed for you (${saved.length})</summary>
              New unpriced requests or a changed cause bring a notice back.
              Usage totals stay the same.
              ${saved.map(
                (gap) =>
                  html`<div class="price-recovery">
                    <span
                      >${gap.model_alias} · ${gap.requests.toLocaleString()}
                      unpriced · latest
                      ${formatLocalDateTime(gap.last_at)}</span
                    >
                    <sl-button
                      size="small"
                      aria-label=${'Restore ' + gap.model_alias}
                      ?disabled=${this.busy}
                      @click=${() => void this.change(gap)}
                      >Restore</sl-button
                    >
                  </div>`
              )}
            </details>`
          : nothing
      }
    </div>`;
  }
}
