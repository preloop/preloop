import { disclose } from '../console-motion';
import { css, html, svg, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import type {
  BriefingSection,
  BudgetFact,
  GatewayDetails,
  GatewayPlane,
  UsageDetails,
  UsageUnit,
} from '../console-briefing-api';
import consoleStyles from '../styles/console-styles.css?inline';
import {
  spentBudget,
  calendarRange,
  priorWords,
  RANGE_LABEL,
  sentenceCase,
  periodWord,
  plural,
  priorDelta,
  trendLabel,
  rollingRange,
} from '../utils/briefing-format';
import { formatCount, formatCountExact } from '../utils/count-format';
import { callersText, causeText, statusText } from '../utils/inbox-wording';
import { formatUsd, formatUsdExact } from '../utils/money';
import { relativeTime } from '../utils/relative-time';
import { briefingBodyStyles } from './briefing-trend';

const DOCS_ORIGIN = 'https://docs.preloop.ai';

/** Complete measurements take precedence over a marked, priced subtotal. */
export function usageSeries(
  data: BriefingSection<UsageDetails>,
  unit: UsageUnit
) {
  const current = data.details.current;
  const selected = data.unit === unit ? data.series : undefined;
  if (unit === 'tokens') return current?.tokens_series ?? selected;
  const complete = current?.dollars_series ?? selected;
  return (
    current?.partial_dollars_series?.map((part, i) => complete?.[i] ?? part) ??
    complete
  );
}

/** Never describe a change in pricing coverage as a change in spend. */
export function usageChartLabel(
  data: BriefingSection<UsageDetails>,
  unit: UsageUnit
) {
  if (unit === 'dollars' && data.coverage.unpriced)
    return `Estimated spend over ${RANGE_LABEL[data.range]}, known prices only`;
  return trendLabel(
    unit === 'tokens' ? 'Tokens' : 'Estimated spend',
    usageSeries(data, unit),
    data.range
  );
}

/** Independent bars leave missing measurements blank and measured zero visible. */
function renderSeries(
  data: BriefingSection<UsageDetails>,
  series: readonly (number | null)[],
  unit: UsageUnit
) {
  const partial =
    unit === 'dollars'
      ? data.details.current?.partial_dollars_series
      : undefined;
  const scale = Math.max(...series.map((value) => value ?? 0)) || 1;
  const date = new Intl.DateTimeFormat(undefined, {
    timeZone: 'UTC',
    month: 'short',
    ...(data.range === '1y' ? { year: 'numeric' } : { day: 'numeric' }),
    ...(data.range === '24h' || data.range === 'today'
      ? { hour: 'numeric', minute: '2-digit' }
      : {}),
  });
  const labels = series.map((value, i) => {
    const time = data.buckets[i]
      ? date.format(new Date(data.buckets[i]))
      : String(i + 1);
    const amount =
      value == null
        ? 'No data'
        : unit === 'tokens'
          ? formatCountExact(value)
          : formatUsdExact(value);
    return `${time} · ${amount}${partial?.[i] != null ? ' · Known prices only' : ''}`;
  });
  // One line names only what this chart draws.
  const outlined = !!partial?.some((value) => value != null);
  const key: string[] = [];
  if (outlined) key.push('Outlined: some requests had no price.');
  if (series.includes(null)) key.push('Blank: no data.');
  return html`<figure class="series">
    <svg
      viewBox="0 0 ${series.length * 10} 60"
      preserveAspectRatio="none"
      role="img"
      aria-label=${usageChartLabel(data, unit)}
    >
      <desc>${labels.join(', ')}</desc>
      ${series.map((value, i) => {
        if (value == null) return nothing;
        const height = Math.max(value === 0 ? 1 : 2, (value / scale) * 58);
        return svg`<rect class=${partial?.[i] != null ? 'partial' : 'complete'}
          x=${10 * i + 1} y=${60 - height} width="8" height=${height}>
          <title>${labels[i]}</title>
        </rect>`;
      })}
    </svg>
    <figcaption class="meta">
      <span>${date.format(new Date(data.since))} UTC</span>
      <span>Now</span>
    </figcaption>
    ${
      key.length
        ? html`<div class="meta ${outlined ? 'key' : ''}">
            ${key.join(' ')}
          </div>`
        : nothing
    }
  </figure>`;
}

const seriesStyles = css`
  figure.series {
    margin: 0;
    min-width: 0;
  }
  figure.series svg {
    display: block;
    inline-size: 100%;
    block-size: 5rem;
    color: var(--sl-color-primary-500);
    fill: currentColor;
    border-bottom: 1px solid var(--sl-color-neutral-300);
  }
  figure.series rect.partial {
    fill-opacity: 0.3;
    stroke: currentColor;
    vector-effect: non-scaling-stroke;
  }
  figure.series .key::before {
    content: '';
    display: inline-block;
    width: 0.65em;
    height: 0.65em;
    border: 1px solid var(--sl-color-primary-500);
    margin-inline-end: 0.4em;
  }
  figure.series figcaption {
    display: flex;
    justify-content: space-between;
  }
`;

/** Budgets as a person reads them: period, soft and hard limit, spend. */
function budgetLine(budget: BudgetFact, asOf: string, sharedMissing: boolean) {
  const start = Date.parse(budget.start ?? ''),
    end = Date.parse(budget.end ?? ''),
    now = Date.parse(asOf);
  const forecast =
    budget.forecast != null &&
    (budget.spend ?? 0) > 0 &&
    end > now &&
    (now - start) / (end - start) >= 0.1;
  const limits = [
    budget.soft != null ? `soft ${formatUsd(budget.soft)}` : '',
    budget.hard != null ? `hard ${formatUsd(budget.hard)}` : '',
  ]
    .filter(Boolean)
    .join(' · ');
  return html`<li>
    <div class="budget">
      <span>${periodWord(budget.period)} limit</span>
      <span class="value">${limits || 'No limit set'}</span>
    </div>
    ${
      sharedMissing
        ? nothing
        : html`<div class="budget meta">
            <span
              >${
                budget.spend == null
                  ? 'Spend not recorded yet'
                  : `${formatUsd(budget.spend)} est. spent this period`
              }</span
            >
            ${
              forecast
                ? html`<span
                    title="Projected spend at the current pace through the end of this budget period"
                    >Forecast ${formatUsd(budget.forecast)} by
                    ${new Date(end).toLocaleDateString()}</span
                  >`
                : nothing
            }
          </div>`
    }
  </li>`;
}

/**
 * Usage, expanded: the unit toggle ($ est. first, Tokens second), the range
 * and its source, the change from the previous period, the token split,
 * requests and tool calls, the series, and the account's budgets with their
 * forecast. A person who may manage budgets gets Configure limits.
 */
@customElement('briefing-usage')
export class BriefingUsage extends LitElement {
  @property({ attribute: false }) data?: BriefingSection<UsageDetails>;
  @property({ type: String }) unit: UsageUnit = 'dollars';
  @property({ type: Boolean }) saving = false;

  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    seriesStyles,
    css`
      :host {
        container-type: inline-size;
      }
      .grid {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
        gap: var(--sl-spacing-large) var(--sl-spacing-x-large);
      }
      .budget {
        display: flex;
        flex-wrap: wrap;
        justify-content: space-between;
        gap: 0 var(--sl-spacing-medium);
      }
      .bar {
        column-gap: var(--sl-spacing-small);
        margin-bottom: var(--sl-spacing-medium);
      }
      .grid > * {
        min-width: 0;
      }
      @container (max-width: 40rem) {
        .grid {
          grid-template-columns: minmax(0, 1fr);
        }
      }
      @container (max-width: 30rem) {
        .budget {
          flex-direction: column;
        }
      }
      .budget .value {
        font-variant-numeric: tabular-nums;
      }
      /* The token split reads as a group of facts, not one dotted run. */
      ul.line {
        list-style: none;
        display: flex;
        flex-wrap: wrap;
        gap: var(--sl-spacing-2x-small) var(--sl-spacing-large);
        margin: 0 0 var(--sl-spacing-medium);
        padding: 0;
        line-height: var(--sl-line-height-normal);
      }
      ul.budgets > li {
        padding-block: var(--sl-spacing-x-small);
      }
      .note {
        margin-block: 0 var(--sl-spacing-small);
      }
      @container (min-width: 62rem) {
        .sparse {
          margin-inline-start: auto;
        }
      }
      .line li {
        display: inline-block;
      }
      .foot {
        margin: var(--sl-spacing-x-small) 0 0;
      }
    `,
  ];

  private changeUnit(event: Event): void {
    const unit = (event.target as HTMLSelectElement).value as UsageUnit;
    this.dispatchEvent(
      new CustomEvent<UsageUnit>('unit-change', {
        detail: unit,
        bubbles: true,
        composed: true,
      })
    );
  }

  render() {
    const data = this.data;
    if (!data) return nothing;
    const d = data.details;
    const current = d.current;
    const prior = d.prior;
    const series = usageSeries(data, this.unit);
    const range = RANGE_LABEL[data.range];
    const unpriced = Number(data.coverage.unpriced ?? 0);
    const missingTokens = Number(data.coverage.missing_tokens ?? 0);
    const delta =
      current?.requests && data.unit === this.unit
        ? priorDelta(data.headline, data.prior, data.range)
        : null;
    const tokens = (value: number | null | undefined, label: string) =>
      value != null ? html`<li>${formatCount(value)} ${label}</li>` : nothing;
    const budgets = (d.budgets ?? []).filter((b) => !b.subject_id);
    // Spend explains the same gap: a price set later changes the estimate,
    // not what a limit has already counted.
    const estimates = usageSeries(data, 'dollars');
    // The days that both cover, so a shorter range cannot hide the gap.
    const countedLess = budgets.some((b) => {
      const start = Date.parse(b.start ?? '');
      if (b.spend == null || Number.isNaN(start)) return false;
      const estimate =
        start <= Date.parse(data.since) && current?.dollars != null
          ? current.dollars
          : data.buckets.reduce(
              (sum, at, i) =>
                Date.parse(at) >= start ? sum + (estimates?.[i] ?? 0) : sum,
              0
            );
      return estimate - b.spend >= 0.01;
    });
    const separate = budgets.filter((b) => !b.matches_range);
    const sharedMissing =
      budgets.length > 1 && budgets.every((b) => b.spend == null);
    const chart = series?.some((v) => v != null);
    return html`<div class="grid">
      <div class="left">
        <div class="bar">
          <select
            aria-label="Unit"
            .value=${this.unit}
            ?disabled=${this.saving}
            @change=${this.changeUnit}
          >
            <option value="dollars" ?selected=${this.unit === 'dollars'}>
              $ est.
            </option>
            <option value="tokens" ?selected=${this.unit === 'tokens'}>
              Tokens
            </option>
          </select>
          <span
            class="meta"
            title=${current?.requests ? formatCountExact(current.requests) + ' requests' : ''}
            >${range} ·
            ${current?.requests ? plural(current.requests, 'request') : 'No model traffic'}
            ${current?.requests && d.source === 'model_gateway' ? '· Model gateway' : nothing}</span
          >
          ${current?.requests && !chart ? html`<span class="meta sparse">${this.unit === 'tokens' ? 'No token counts available' : 'No prices available'}</span>` : nothing}
        </div>
        ${
          current?.requests
            ? html`<ul class="line meta" aria-label="Usage facts">
                ${
                  this.unit === 'tokens'
                    ? html`<li
                        title=${current.dollars == null ? '' : formatUsdExact(current.dollars)}
                      >
                        ${
                          current.dollars == null
                            ? 'Price unavailable'
                            : formatUsd(current.dollars) + ' est.'
                        }
                      </li>`
                    : current.tokens == null
                      ? html`<li>Tokens not reported</li>`
                      : nothing
                }
                ${tokens(current.input, 'input')}
                ${tokens(current.output, 'output')}
                ${tokens(current.cache_read, 'cache read')}
                ${tokens(current.cache_creation, 'cache write')}
                ${tokens(current.reasoning, 'reasoning')}
                ${
                  current.failed != null
                    ? html`<li>${formatCount(current.failed)} failed</li>`
                    : nothing
                }
                ${
                  d.tool_calls != null
                    ? html`<li>${plural(d.tool_calls, 'tool call')}</li>`
                    : nothing
                }
                ${delta ? html`<li>${delta}</li>` : nothing}
              </ul>`
            : d.tool_calls != null
              ? html`<p class="note">${plural(d.tool_calls, 'tool call')}</p>`
              : nothing
        }
        ${
          prior && current?.requests
            ? html`<p class="note">
                ${sentenceCase(priorWords(data.range))}:
                ${
                  this.unit === 'tokens'
                    ? prior.tokens == null
                      ? 'tokens unavailable'
                      : plural(prior.tokens, 'token')
                    : prior.dollars == null
                      ? 'price unavailable'
                      : formatUsd(prior.dollars) + ' est.'
                },
                ${plural(prior.requests, 'request')}.
              </p>`
            : nothing
        }
        ${
          // The row above says it, unless a reached limit took its place.
          unpriced && spentBudget(data.details)
            ? html`<p class="note">
                ${plural(unpriced, 'request')} without a price: spend counts
                known prices only.
              </p>`
            : nothing
        }
        ${
          missingTokens
            ? html`<p class="note">
                ${plural(missingTokens, 'request')} reported no token count.
              </p>`
            : nothing
        }
      </div>
      <div>
        ${
          current?.requests && chart && series
            ? renderSeries(data, series, this.unit)
            : nothing
        }
        ${data.coverage.budgets === 'unavailable' ? html`<p class="note">Budgets could not load.</p>` : nothing}
        ${
          budgets.length
            ? html`<ul class="list budgets">
                  ${budgets.map((b) => budgetLine(b, data.as_of, sharedMissing))}
                </ul>
                ${
                  countedLess
                    ? html`<p class="note" data-testid="budget-counted">
                        A limit counts the price known when each request ran, so
                        it can show less than the estimate.
                      </p>`
                    : nothing
                }
                ${
                  sharedMissing || separate.length
                    ? html`<p class="note">
                        ${sharedMissing ? 'Spend not recorded yet.' : nothing}
                        ${
                          separate.length
                            ? html`${
                                separate.length === budgets.length
                                  ? 'Calendar limits'
                                  : separate
                                      .map((b) => periodWord(b.period))
                                      .join(', ') + ' limits'
                              }
                              compared separately from
                              ${calendarRange(data.range) ? range : `the ${range} range`}.`
                            : nothing
                        }
                      </p>`
                    : nothing
                }`
            : data.coverage.budgets === 'unavailable'
              ? nothing
              : html`<p class="note">No account limit.</p>`
        }
        <div class="bar foot">
          ${d.scoped_budgets ? html`<span class="meta">${plural(d.scoped_budgets, 'scoped budget')}</span>` : nothing}
          <span class="end">
            ${
              d.can_manage
                ? html`<button
                    class="link"
                    @click=${() =>
                      this.dispatchEvent(
                        new CustomEvent('configure-limits', {
                          bubbles: true,
                          composed: true,
                        })
                      )}
                  >
                    Configure limits
                  </button>`
                : nothing
            }
            <a href="/console/spend">Open Spend</a>
          </span>
        </div>
      </div>
    </div>`;
  }
}

const FORMATS = [
  ['/openai/v1', 'OpenAI'],
  ['/anthropic/v1', 'Anthropic'],
  ['/google/v1', 'Google'],
] as const;

/**
 * Gateway, expanded: the model gateway and tool firewall rows, each served
 * or idle with its endpoint, Copy, format, docs, requests, failures and any
 * observed rate limits; then the active key count and Manage keys.
 */
type Limit = NonNullable<GatewayPlane['limits']>[number];

const limitRow = (limit: Limit): unknown =>
  html`<li>
    ${[limit.provider, limit.model].filter(Boolean).join(' · ')}
    ${
      limit.requests_limit != null
        ? html` ·
          ${limit.requests_remaining == null ? 'Unknown' : formatCount(limit.requests_remaining)}
          of ${formatCount(limit.requests_limit)} requests left`
        : nothing
    }
    ${
      limit.tokens_limit != null
        ? html` ·
          ${limit.tokens_remaining == null ? 'Unknown' : formatCount(limit.tokens_remaining)}
          of ${formatCount(limit.tokens_limit)} tokens left`
        : nothing
    }
    ${limit.at ? html` · <time datetime=${limit.at}>${new Date(limit.at).toLocaleString()}</time>` : nothing}
  </li>`;

@customElement('briefing-gateway')
export class BriefingGateway extends LitElement {
  @property({ attribute: false }) data?: BriefingSection<GatewayDetails>;
  @state() private format: string = FORMATS[0][0];
  @state() private copied = '';
  @state() private copyError = false;
  @state() private allLimits = false;

  /** The row's See cause: put the reasons under the reader's focus. */
  async showCauses(): Promise<void> {
    await this.updateComplete;
    const causes = this.renderRoot.querySelector<HTMLElement>('#causes');
    causes?.focus({ preventScroll: true });
    causes?.scrollIntoView({ block: 'nearest' });
  }

  static styles = [
    unsafeCSS(consoleStyles),
    briefingBodyStyles,
    css`
      .plane {
        display: grid;
        grid-template-columns: 11rem minmax(0, 1fr) auto;
        align-items: center;
        gap: var(--sl-spacing-x-small) var(--sl-spacing-medium);
        padding: var(--sl-spacing-x-small) 0;
      }
      .plane + .plane {
        border-top: 1px solid var(--console-hairline);
      }
      .name {
        display: flex;
        align-items: baseline;
        gap: var(--sl-spacing-x-small);
      }
      .state {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .state.served {
        color: var(--sl-color-success-600);
      }
      .endpoint {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-width: 0;
      }
      code {
        font-family: var(--console-font-mono);
        font-size: var(--console-text-meta);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        min-width: 0;
      }
      .stats {
        grid-column: 1 / -1;
      }
      .limits {
        grid-column: 1 / -1;
      }
      h3 {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-meta);
        font-weight: 600;
        color: var(--console-meta-color);
      }
      h3:focus {
        outline: none;
      }
      .causes {
        margin-bottom: var(--sl-spacing-medium);
      }
      .causes .meta {
        display: block;
      }
      @media (max-width: 767px) {
        .plane {
          grid-template-columns: minmax(0, 1fr);
        }
        .stats {
          grid-row: 2;
        }
        code {
          white-space: normal;
          overflow-wrap: anywhere;
        }
      }
    `,
  ];

  private async copy(url: string, label: string): Promise<void> {
    this.copyError = false;
    try {
      await navigator.clipboard.writeText(url);
    } catch {
      this.copyError = true;
      this.copied = '';
      return;
    }
    this.copied = label;
    this.dispatchEvent(
      new CustomEvent('show-toast', {
        bubbles: true,
        composed: true,
        detail: { message: `${label} endpoint copied` },
      })
    );
  }

  private plane(kind: 'model' | 'tool', plane: GatewayPlane) {
    const name = kind === 'model' ? 'Model gateway' : 'Tool firewall';
    const path =
      kind === 'model'
        ? plane.endpoints.includes(this.format)
          ? this.format
          : plane.endpoints[0]
        : plane.endpoints[0];
    const url = `${window.location.origin}${path ?? ''}`;
    const noun = kind === 'model' ? 'request' : 'call';
    return html`<div class="plane" data-plane=${kind}>
      <div class="name">
        <strong>${name}</strong>
        <span class="state ${plane.served ? 'served' : ''}"
          >${plane.served ? 'Served' : 'Idle'}</span
        >
      </div>
      <div class="endpoint">
        <code title=${url}>${url.replace(/^https?:\/\//, '')}</code>
        <button
          class="quiet"
          aria-label=${`Copy the ${name} endpoint`}
          @click=${() => this.copy(url, name)}
        >
          ${this.copied === name ? 'Copied' : 'Copy'}
        </button>
      </div>
      <div class="end">
        ${
          kind === 'model'
            ? html`<select
                aria-label="Model API format"
                .value=${this.format}
                @change=${(e: Event) => {
                  this.copied = '';
                  this.format = (e.target as HTMLSelectElement).value;
                }}
              >
                ${FORMATS.filter(([p]) => plane.endpoints.includes(p)).map(
                  ([p, label]) =>
                    html`<option value=${p} ?selected=${p === this.format}>
                      ${label}
                    </option>`
                )}
              </select>`
            : nothing
        }
        <a href=${DOCS_ORIGIN + plane.docs} target="_blank" rel="noopener"
          >Docs</a
        >
      </div>
      <div class="stats meta">
        ${plural(plane.requests, noun)} ·
        ${plane.failed ? plural(plane.failed, 'failure') : 'No failures'}
        ${
          plane.rate_limited
            ? html` · ${plural(plane.rate_limited, 'rate-limited request')}`
            : nothing
        }
      </div>
      ${
        plane.limits?.length
          ? html`<ul class="list limits meta">
                ${plane.limits.slice(0, 6).map(limitRow)}
                ${disclose(this.allLimits, () => plane.limits!.slice(6).map(limitRow))}
              </ul>
              ${plane.limits.length > 6 ? html`<button class="link" aria-expanded=${this.allLimits} @click=${() => (this.allLimits = !this.allLimits)}>${this.allLimits ? 'Show fewer limits' : 'Show all ' + plane.limits.length + ' limits'}</button>` : nothing}`
          : nothing
      }
    </div>`;
  }

  /** Why model requests failed: the error, who called, and the cause. */
  private causes(data: BriefingSection<GatewayDetails>) {
    const plane = data.details.planes?.model;
    if (!plane?.failures?.length) return nothing;
    const listed = plane.failures.reduce((sum, g) => sum + (g.count ?? 0), 0);
    const rest = plane.failed - listed;
    return html`<section class="causes">
      <h3 id="causes" tabindex="-1">Why model requests failed</h3>
      <ul class="list">
        ${plane.failures.map((group) => {
          const who = callersText(group);
          return html`<li>
            ${statusText(group.status_code, group.cause)} ·
            ${plural(group.count ?? 0, 'request')}
            <span class="meta"
              >${who ? `${who} · ` : ''}${group.model ? `${group.model} · ` : ''}last
              ${relativeTime(group.at ?? data.as_of)}.
              ${causeText(group, group.model ?? 'The model')}
              ${group.over ? 'This is over.' : nothing}</span
            >
          </li>`;
        })}
      </ul>
      ${rest > 0 ? html`<p class="note">${plural(rest, 'request')} failed for other reasons.</p>` : nothing}
      ${
        // The Inbox holds a week of failures, without outages that ended.
        plane.failures.some(
          (g) =>
            !g.over &&
            Date.parse(data.as_of) - Date.parse(g.at ?? '') < 7 * 24 * 3600_000
        )
          ? html`<a href="/console/inbox?kind=failures">Fix in Inbox</a>`
          : html`<a
              href=${`/console/spend/gateway?result=failed&range=${rollingRange(data.range)}`}
              >Open failed requests</a
            >`
      }
    </section>`;
  }

  render() {
    const data = this.data;
    if (!data) return nothing;
    const { planes = {}, active_keys, manage_keys } = data.details;
    return html`${this.copyError ? html`<p role="alert">Could not copy. Select the endpoint to copy it.</p>` : nothing}${this.causes(data)}${planes.model ? this.plane('model', planes.model) : nothing}
      ${planes.tool ? this.plane('tool', planes.tool) : nothing}
      ${
        data.coverage.limits === 'unavailable'
          ? html`<p class="note">Rate limits could not load.</p>`
          : nothing
      }
      <div class="bar" style="margin: var(--sl-spacing-small) 0 0">
        <span class="meta"
          >${
            active_keys == null
              ? ''
              : active_keys
                ? plural(active_keys, 'active key')
                : 'No active keys'
          }
          · ${RANGE_LABEL[data.range]}</span
        >
        ${
          manage_keys === '/console/settings/api-keys'
            ? html`<span class="end"
                ><a href=${manage_keys}>Manage keys</a></span
              >`
            : nothing
        }
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'briefing-usage': BriefingUsage;
    'briefing-gateway': BriefingGateway;
  }
}
