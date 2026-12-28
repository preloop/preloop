import { css, html, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/spinner/spinner.js';
import {
  ALLOWANCE_DIMENSIONS,
  getAllowance,
  getAllowanceBreakdown,
  type AllowanceBreakdown,
  type AllowanceDimension,
  type AllowancePeriod,
  type AllowanceStatus,
} from '../../allowance-api';
import { AuthedElement } from '../../api';
import '../../components/view-header';
import { consoleHref } from '../../console-route-aliases';
import consoleStyles from '../../styles/console-styles.css?inline';
import { pageFrameStyles } from '../../styles/page-frame';
import { formatCount } from '../../utils/count-format';
import { formatUsd, formatUsdExact } from '../../utils/money';

const LONG_DATE = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric',
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
});
const MONTH = new Intl.DateTimeFormat('en-GB', {
  month: 'long',
  year: 'numeric',
  timeZone: 'UTC',
});

/** A signed amount: the meter can count less than the records say. */
function amount(value: string): string {
  const number = Number(value);
  return number < 0 ? `-${formatUsd(-number)}` : formatUsd(number);
}

/**
 * The allowance for built-in models: what is used, where it went, what
 * happens when it runs out, and how to continue with it or without it.
 */
@customElement('allowance-view')
export class AllowanceView extends AuthedElement {
  @state() private status: AllowanceStatus | null = null;
  @state() private month: AllowanceBreakdown | null = null;
  @state() private period: AllowancePeriod = 'current';
  @state() private by: AllowanceDimension = 'sources';
  @state() private loading = true;
  @state() private monthLoading = true;
  @state() private failed = false;
  @state() private monthFailed = false;

  private request = new AbortController();
  private monthRequest?: AbortController;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
      }
      .page {
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-medium);
      }
      section {
        padding: var(--sl-spacing-large);
        border: 1px solid var(--console-card-border, transparent);
        border-radius: var(--sl-border-radius-large);
        background: var(--console-surface);
      }
      h2 {
        margin: 0 0 var(--sl-spacing-small);
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      p {
        margin: 0 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-body);
        max-width: 72ch;
      }
      .figure {
        font-size: var(--console-stat-value);
        font-weight: 600;
        font-variant-numeric: tabular-nums;
      }
      .figure small {
        font-size: var(--console-text-body);
        font-weight: 400;
        color: var(--console-meta-color);
      }
      .track {
        height: 6px;
        margin: var(--sl-spacing-small) 0 var(--sl-spacing-medium);
        border-radius: 999px;
        background: var(--sl-color-neutral-200);
        overflow: hidden;
      }
      .track div {
        height: 100%;
        background: var(--console-chart, var(--sl-color-primary-600));
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .ways {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr));
        gap: var(--sl-spacing-medium);
        margin-top: var(--sl-spacing-medium);
      }
      .ways p {
        margin-top: var(--sl-spacing-x-small);
      }
      .table {
        overflow-x: auto;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        font-size: var(--console-text-body);
      }
      th,
      td {
        padding: var(--sl-spacing-x-small) var(--sl-spacing-small)
          var(--sl-spacing-x-small) 0;
        border-bottom: 1px solid var(--console-hairline);
        text-align: left;
        overflow-wrap: anywhere;
      }
      th {
        font-size: var(--console-text-meta);
        font-weight: 500;
        color: var(--console-meta-color);
      }
      .num {
        width: 1%;
        text-align: right;
        white-space: nowrap;
        font-variant-numeric: tabular-nums;
      }
      tfoot td {
        border: 0;
        font-weight: 600;
      }
      ol {
        margin: 0;
        padding-left: 1.25rem;
        font-size: var(--console-text-body);
      }
      ol > li {
        margin-bottom: var(--sl-spacing-medium);
      }
      ol p {
        margin: 2px 0 0;
      }
      ul {
        margin: var(--sl-spacing-2x-small) 0 0;
        padding-left: 1rem;
      }
      a {
        color: var(--console-link-color);
      }
      h2:focus-visible {
        outline: 2px solid var(--sl-color-primary-600);
        outline-offset: 2px;
      }
    `,
    pageFrameStyles,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    if (new URLSearchParams(location.search).get('period') === 'previous')
      this.period = 'previous';
    window.addEventListener('hashchange', this.toAnchor);
    void this.load();
    void this.loadMonth();
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener('hashchange', this.toAnchor);
    this.request.abort();
    this.monthRequest?.abort();
  }

  private async load(): Promise<void> {
    this.request = new AbortController();
    const { signal } = this.request;
    this.loading = true;
    this.failed = false;
    try {
      this.status = await getAllowance(signal);
    } catch {
      if (signal.aborted) return;
      this.failed = true;
    }
    this.loading = false;
    await this.updateComplete;
    this.toAnchor();
  }

  private async loadMonth(): Promise<void> {
    this.monthRequest?.abort();
    const request = (this.monthRequest = new AbortController());
    this.monthLoading = true;
    this.monthFailed = false;
    try {
      const month = await getAllowanceBreakdown(this.period, request.signal);
      if (request.signal.aborted) return;
      this.month = month;
    } catch {
      if (request.signal.aborted) return;
      this.monthFailed = true;
    }
    this.monthLoading = false;
    // The table above the steps decides where they are.
    await this.updateComplete;
    this.toAnchor();
  }

  /** An email links to the steps; the browser cannot find them in here. */
  private toAnchor = (): void => {
    if (location.hash !== '#own-model') return;
    const target = this.renderRoot.querySelector<HTMLElement>('#own-model h2');
    target?.scrollIntoView({ block: 'start' });
    target?.focus({ preventScroll: true });
  };

  private choose(period: AllowancePeriod): void {
    if (period === this.period) return;
    this.period = period;
    const url = new URL(location.href);
    if (period === 'previous') url.searchParams.set('period', period);
    else url.searchParams.delete('period');
    history.replaceState(history.state, '', url);
    void this.loadMonth();
  }

  private renderStanding(status: AllowanceStatus) {
    const { allowance } = status;
    const limit = Number(allowance.limit_usd);
    const spent = Number(allowance.spent_usd);
    const share = limit > 0 ? Math.min(spent / limit, 1) : 1;
    const credit = Number(status.credit_usd);
    return html`<section aria-labelledby="used">
      <h2 id="used">
        ${allowance.basis === 'one_time' ? 'One-time credit' : 'This month'}
      </h2>
      <div class="figure" data-testid="allowance-used">
        ${formatUsd(spent)}
        <small
          >of ${formatUsd(limit)} used, ${formatUsd(Number(allowance.left_usd))}
          left</small
        >
      </div>
      <div
        class="track"
        role="progressbar"
        aria-label="Allowance used"
        aria-valuemin="0"
        aria-valuemax="100"
        aria-valuenow=${Math.floor(share * 100)}
      >
        <div style=${`width:${share * 100}%`}></div>
      </div>
      <p>${status.renewal}</p>
      ${status.at_limit.map((line) => html`<p>${line}</p>`)}
      ${credit > 0 ? html`<p>Prepaid credit: ${formatUsd(credit)}.</p>` : nothing}
      <div class="ways">
        ${status.ways.map(
          (way, index) =>
            html`<div>
              ${
                way.path
                  ? html`<sl-button
                      size="small"
                      variant=${index === 0 ? 'primary' : 'default'}
                      href=${consoleHref(way.path)}
                      >${way.label}</sl-button
                    >`
                  : html`<strong>${way.label}</strong>`
              }
              <p class="meta">${way.detail}</p>
            </div>`
        )}
      </div>
    </section>`;
  }

  private renderMonth() {
    const period = (value: AllowancePeriod, label: string) =>
      html`<sl-button
        size="small"
        variant=${this.period === value ? 'primary' : 'default'}
        aria-pressed=${this.period === value}
        @click=${() => this.choose(value)}
        >${label}</sl-button
      >`;
    return html`<section aria-labelledby="where">
      <h2 id="where">Where it went</h2>
      <div class="page-bar">
        ${period('current', 'This month')} ${period('previous', 'Last month')}
        <label
          >By
          <select
            @change=${(event: Event) => {
              this.by = (event.target as HTMLSelectElement)
                .value as AllowanceDimension;
            }}
          >
            ${Object.entries(ALLOWANCE_DIMENSIONS).map(
              ([key, label]) =>
                html`<option value=${key} ?selected=${this.by === key}>
                  ${label.toLowerCase()}
                </option>`
            )}
          </select>
        </label>
      </div>
      ${this.renderTable()}
    </section>`;
  }

  private renderTable() {
    if (this.monthFailed)
      return html`<p role="alert">
        Could not load where it went.
        <sl-button size="small" @click=${() => void this.loadMonth()}
          >Try again</sl-button
        >
      </p>`;
    const month = this.month;
    if (!month)
      return this.monthLoading
        ? html`<p role="status"><sl-spinner></sl-spinner> Loading</p>`
        : nothing;
    const total = Number(month.total_usd);
    const unmetered = Number(month.not_metered_usd);
    const start = new Date(month.period_start);
    const lines = month[this.by];
    return html`<div aria-busy=${this.monthLoading}>
      ${
        month.metered_since
          ? html`<p class="meta" data-testid="metered-since">
              Metered since ${LONG_DATE.format(new Date(month.metered_since))}.
              Before that, ${formatUsd(unmetered)} was used in
              ${MONTH.format(start)} and did not count.
            </p>`
          : unmetered > 0
            ? html`<p class="meta" data-testid="not-metered">
                ${MONTH.format(start)} was not metered. Usage records show
                ${formatUsd(unmetered)}, which did not count.
              </p>`
            : nothing
      }
      ${
        month.account_wide
          ? nothing
          : html`<p class="meta">
              You see your own use. Everybody else is one amount.
            </p>`
      }
      ${
        lines.length === 0
          ? html`<p>
              No metered use of built-in models in ${MONTH.format(start)}.
            </p>`
          : html`<div class="table">
              <table>
                <thead>
                  <tr>
                    <th scope="col">${ALLOWANCE_DIMENSIONS[this.by]}</th>
                    <th scope="col" class="num">Calls</th>
                    <th scope="col" class="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  ${lines.map(
                    (line) =>
                      html`<tr>
                        <td>
                          ${this.by === 'days' && line.key !== 'unmatched' ? LONG_DATE.format(new Date(line.key)) : line.name}
                        </td>
                        <td class="num">
                          ${line.calls === null ? '' : formatCount(line.calls)}
                        </td>
                        <td
                          class="num"
                          title=${formatUsdExact(Number(line.cost_usd))}
                        >
                          ${amount(line.cost_usd)}
                        </td>
                      </tr>`
                  )}
                </tbody>
                <tfoot>
                  <tr>
                    <td colspan="2">
                      Total${Number(month.from_credit_usd) > 0 ? html` <span class="meta">${formatUsd(Number(month.from_allowance_usd))} from the allowance, ${formatUsd(Number(month.from_credit_usd))} from credit</span>` : nothing}
                    </td>
                    <td class="num" title=${formatUsdExact(total)}>
                      ${formatUsd(total)}
                    </td>
                  </tr>
                </tfoot>
              </table>
            </div>`
      }
    </div>`;
  }

  private renderOwnModel(status: AllowanceStatus) {
    const own = status.own_model;
    return html`<section id="own-model" aria-labelledby="own-model-title">
      <h2 id="own-model-title" tabindex="-1">Use your own model</h2>
      <p>
        Calls to a model with your own key do not use the allowance. Your
        provider bills them.
      </p>
      ${
        own.can_edit_models
          ? nothing
          : html`<p>
              You cannot change models in this account. Ask an owner or an admin
              to do steps 1 and 2.
            </p>`
      }
      <ol>
        <li>
          <a href=${consoleHref('/console/models?dialog=add')}>Add a model</a>
          with your provider key.
        </li>
        <li>
          Make it the default in
          <a href=${consoleHref('/console/models')}>Models</a>.
          <p class="meta" data-testid="own-default">
            ${
              own.default_model === null
                ? 'There is no default now.'
                : own.default_is_built_in
                  ? `The default now is ${own.default_model}, a built-in model.`
                  : `Done: the default is ${own.default_model}, your own model.`
            }
          </p>
        </li>
        <li>
          Choose it for each flow that uses a built-in model.
          ${
            own.flows.length
              ? html`<ul data-testid="own-flows">
                  ${own.flows.map(
                    (flow) =>
                      html`<li>
                        <a
                          href=${consoleHref(`/console/flows/${encodeURIComponent(flow.id)}?edit=true`)}
                          >${flow.name}</a
                        >
                      </li>`
                  )}
                </ul>`
              : html`<p class="meta">
                  None of the flows you can see uses a built-in model.
                </p>`
          }
        </li>
        <li>
          Choose it for the
          <a href=${consoleHref('/console/agents/preloop_agent')}
            >Preloop agent</a
          >.
        </li>
      </ol>
    </section>`;
  }

  render() {
    return html`<div class="page console-page-body">
      <view-header
        headerText="Built-in allowance"
        description="What your plan includes for the models that Preloop provides."
        .crumbs=${[{ label: 'Spend', href: consoleHref('/console/spend') }]}
      ></view-header>
      ${
        this.loading
          ? html`<p role="status"><sl-spinner></sl-spinner> Loading</p>`
          : this.failed
            ? html`<p role="alert">
                Could not load the allowance.
                <sl-button size="small" @click=${() => void this.load()}
                  >Try again</sl-button
                >
              </p>`
            : this.status
              ? html`${this.renderStanding(this.status)}${this.renderMonth()}${this.renderOwnModel(this.status)}`
              : html`<p data-testid="no-allowance">
                  There is no allowance to show. This account has no limited
                  allowance for built-in models, or you may not see its spend.
                </p>`
      }
    </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'allowance-view': AllowanceView;
  }
}
