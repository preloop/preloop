import {
  LitElement,
  css,
  html,
  nothing,
  unsafeCSS,
  type PropertyValues,
} from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import styles from '../styles/console-styles.css?inline';
import { replaceListFilters } from '../utils/list-filter-url';
import { currentConsoleSession } from '../console-session';
import { sessionHref } from '../utils/session-window';
import { hasPermission } from '../permissions';
import { consoleHref } from '../console-route-aliases';
import { read, formatShare, SpendReadError } from '../spend-api';
import {
  type PullPage,
  type PullDetail,
  type CostSummary,
  readSummary,
  readPull,
  estimated,
  partCost,
  caveats,
  subtotal,
  exclusions,
} from '../pull-request-cost';

@customElement('pull-request-spend')
export class PullRequestSpend extends LitElement {
  static styles = [
    unsafeCSS(styles),
    css`
      :host {
        display: grid;
        min-width: 0;
        gap: 16px;
        overflow-wrap: anywhere;
      }
      section {
        background: var(--console-surface);
        border-radius: var(--sl-border-radius-large);
        min-width: 0;
      }
      .line,
      .facts,
      .tools,
      .contributor {
        display: flex;
        align-items: baseline;
        gap: 10px 20px;
        flex-wrap: wrap;
      }
      .line,
      .facts,
      .note {
        padding: 14px 18px;
      }
      .facts,
      .note,
      .contributor {
        border-top: 1px solid var(--console-hairline);
      }
      .facts {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
      }
      .facts span,
      .meta,
      .note,
      small {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      small,
      b {
        display: block;
      }
      b {
        font-weight: 600;
        color: var(--sl-color-neutral-1000);
        font-size: var(--console-text-body);
      }
      strong {
        font-size: var(--console-stat-value);
      }
      button,
      select {
        cursor: pointer;
        background: transparent;
        color: inherit;
        font: inherit;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
        padding: 6px 10px;
      }
      button:disabled {
        opacity: 0.5;
        cursor: default;
      }
      .grow {
        flex: 1;
      }
      table {
        width: 100%;
        border-collapse: collapse;
        table-layout: fixed;
      }
      th,
      td {
        padding: 12px 16px;
        text-align: left;
        border-bottom: 1px solid var(--console-hairline);
      }
      th:first-child {
        width: 38%;
      }
      th:nth-child(2),
      td:nth-child(2),
      th:nth-child(3),
      td:nth-child(3) {
        text-align: right;
      }
      .chip {
        display: inline-block;
        font-size: var(--console-text-meta);
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-pill);
        padding: 2px 8px;
      }
      .name {
        border: 0;
        padding: 0;
        text-align: left;
        font-weight: 600;
      }
      .contributor {
        padding: 9px 0;
      }
      .parts {
        grid-template-columns: repeat(4, minmax(0, 1fr));
        border: 0;
        padding: 0 0 16px;
      }
      .stroke {
        min-height: 145px;
      }
      @media (max-width: 767px) {
        thead {
          display: none;
        }
        tr {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto;
          padding: 10px 14px;
          border-bottom: 1px solid var(--console-hairline);
        }
        td {
          border: 0;
          padding: 3px 0;
        }
        td:nth-child(3) {
          text-align: left;
        }
        td:nth-child(4) {
          max-width: 145px;
        }
        .detail {
          display: block;
        }
        .parts,
        .facts {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
        button,
        select {
          min-height: 44px;
        }
      }
    `,
  ];
  @property() period = '';
  @property() query = '';
  @property() fixHref = '';
  @state() private summary?: CostSummary;
  @state() private page?: PullPage;
  @state() private detail?: PullDetail;
  @state() private selected =
    new URLSearchParams(location.search).get('pr') || '';
  @state() private filter = '';
  @state() private sort = 'amount';
  @state() private offset = 0;
  @state() private summaryError = false;
  @state() private pageError = false;
  @state() private detailError = false;
  private summaryRead?: AbortController;
  private pageRead?: AbortController;
  private detailRead?: AbortController;
  private get names() {
    return hasPermission(currentConsoleSession()?.permissions, 'view_projects');
  }
  protected updated(changed: PropertyValues) {
    if (changed.has('period')) {
      void this.loadSummary();
      if (this.selected && this.names) void this.open(this.selected);
    }
    if (changed.has('period') || changed.has('query')) this.reset();
  }
  disconnectedCallback() {
    this.summaryRead?.abort();
    this.pageRead?.abort();
    this.detailRead?.abort();
    super.disconnectedCallback();
  }
  private reset() {
    this.offset = 0;
    if (this.names) void this.loadPage();
  }
  private async loadSummary() {
    this.summaryRead?.abort();
    const { signal } = (this.summaryRead = new AbortController());
    this.summary = undefined;
    this.summaryError = false;
    try {
      const data = await readSummary(new URLSearchParams(this.period), signal);
      if (!signal.aborted) this.summary = data;
    } catch {
      if (!signal.aborted) this.summaryError = true;
    }
  }
  private async loadPage() {
    this.pageRead?.abort();
    const { signal } = (this.pageRead = new AbortController());
    this.page = undefined;
    this.pageError = false;
    const params = new URLSearchParams(this.period);
    if (this.filter) params.set('state', this.filter);
    params.set('search', this.query);
    params.set('sort', this.sort);
    params.set('limit', '50');
    params.set('offset', String(this.offset));
    try {
      const data = await read<PullPage>('/cost/pull-requests', params, signal);
      if (!signal.aborted) this.page = data;
    } catch {
      if (!signal.aborted) this.pageError = true;
    }
  }
  private async open(key: string) {
    this.detailRead?.abort();
    const { signal } = (this.detailRead = new AbortController());
    this.selected = key;
    this.detail = undefined;
    this.detailError = false;
    replaceListFilters({ pr: key || null });
    if (!key) return;
    const params = new URLSearchParams(this.period);
    params.set('key', key);
    try {
      const data = await readPull(params, signal);
      if (!signal.aborted) this.detail = data;
    } catch (e) {
      if (!signal.aborted) {
        if (e instanceof SpendReadError && e.status === 404) this.selected = '';
        else this.detailError = true;
      }
    }
  }
  private card() {
    const s = this.summary,
      a = s?.per_pull_request;
    if (this.summaryError)
      return html`<p>
        Could not load the average.
        <button @click=${this.loadSummary}>Retry</button>
      </p>`;
    if (!s || !a)
      return html`<section class="stroke" aria-busy="true">
        Loading average…
      </section>`;
    return html`<section>
      <div class="line">
        ${a.mean == null ? subtotal(a, 'merged pull requests') : html`<span><strong>${estimated(a.mean)}</strong> per merged pull request</span><span class="meta">From ${a.counted} of ${a.of} merged pull requests. ${exclusions(a)}</span>`}
      </div>
      <div class="facts">
        ${[
          [
            s.per_review?.of
              ? `Review, each · ${s.per_review.counted} of ${s.per_review.of}`
              : 'Review, each',
            s.per_review?.mean,
          ],
          ['Median', a.median],
          ['9 in 10 under', a.p90],
        ].map(
          ([label, v]) =>
            html`<span
              >${label}<b>${v == null ? '—' : estimated(Number(v))}</b></span
            >`
        )}
        ${[s.open, s.closed].map((p, i) => html`<span>${i ? 'Closed without merge' : 'Still open'}<b>${partCost(p)} · ${p.count}</b></span>`)}
      </div>
      <div class="note">
        ${this.fixHref && (a.left_out?.unpriced || a.left_out?.partial) ? html`<a href=${this.fixHref}>Set price</a> · ` : nothing}
        Each merged pull request counts once, with retries and work up to the
        end of the period. Pull requests without agent work are excluded.
        ${caveats(s)}
      </div>
    </section>`;
  }
  private contributor(c: PullDetail['contributors'][number], number: string) {
    const permissions = currentConsoleSession()?.permissions;
    if (c.kind === 'run') {
      const label = `${c.flow} · ${c.posted ? 'Posted a review' : c.status}`;
      return hasPermission(permissions, 'view_flows')
        ? html`<a
            href=${consoleHref('/console/runs/' + encodeURIComponent(c.id))}
            >${label}</a
          >`
        : label;
    }
    const others = c.shared_with?.map((k) =>
      k.includes('/') ? '#' + k.split('/').pop() : k
    );
    return html`${hasPermission(permissions, 'view_runtime_sessions') ? html`<a href=${sessionHref(c.id)}>Agent session</a>` : 'Agent session'}
    ${others?.length ? ' · named #' + number + ' and ' + others.join(', ') : ''}
    ${c.share === 0.5 ? ' · half counted to each' : c.share && c.share < 1 ? ' · ' + formatShare(c.share) + ' counted here' : ''}`;
  }
  private breakdown() {
    const d = this.detail;
    if (this.detailError)
      return html`Could not load the pull request’s cost.
        <button @click=${() => this.open(this.selected)}>Retry</button>`;
    if (!d) return html`<div aria-busy="true">Loading contributions…</div>`;
    return html`<div class="facts parts">
        <span
          >Review<b>${partCost(d.parts.review)}</b>${d.parts.review.count}
          attempts</span
        ><span
          >Other runs<b>${partCost(d.parts.runs)}</b>${d.parts.runs.count}
          runs</span
        ><span
          >Sessions<b>${d.sessions === 'left_out' ? 'Not counted' : partCost(d.parts.sessions)}</b>${d.older_sessions ? 'Last 90 days' : ''}</span
        ><span>All time<b>${estimated(d.amount)}</b></span>
      </div>
      ${d.contributors.map((c) => html`<div class="contributor"><span class="grow">${this.contributor(c, d.number)}</span>${estimated(c.amount)}</div>`)}
      ${d.contributors_more ? html`<p>${d.contributors_more} more contributors included.</p>` : nothing}${caveats(d)}`;
  }
  private table() {
    const page = this.page;
    if (!this.names)
      return html`<p>
        Pull request names need access to repositories. An admin can grant it.
      </p>`;
    if (this.pageError)
      return html`<p>
        Could not load pull requests.
        <button @click=${this.loadPage}>Retry</button>
      </p>`;
    if (!page)
      return html`<section class="stroke" aria-busy="true">
        Loading pull requests…
      </section>`;
    const pinned =
      this.selected && !page.rows.some((r) => r.key === this.selected);
    return html`${page.sessions === 'left_out' && this.summary?.sessions !== 'left_out' ? caveats(page) : nothing}
      ${!page.rows.length ? html`<p>No pull request has agent cost in this selection. Cost appears here when a flow run or an agent session works on a pull request.</p>` : nothing}
      <section>
        <table>
          <thead>
            <tr>
              <th>Pull request</th>
              <th>USD est.</th>
              <th>Share</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            ${
              pinned
                ? html`<tr class="detail">
                    <td colspan="4">
                      ${this.detail ? html`<button class="name" aria-expanded="true" @click=${() => this.open('')}>${this.detail.repository} #${this.detail.number}</button> ${this.detail.amount_in_window == null ? 'No spend on this pull request in this period.' : 'Outside this page.'}` : nothing}${this.breakdown()}
                    </td>
                  </tr>`
                : nothing
            }
            ${page.rows.map(
              (r) =>
                html`<tr>
                    <td>
                      <button
                        class="name"
                        aria-expanded=${r.key === this.selected}
                        @click=${() => this.open(r.key === this.selected ? '' : r.key)}
                      >
                        ${r.repository} #${r.number}</button
                      ><small
                        >${r.title ? r.title + ' · ' : ''}${r.state === 'unknown' ? 'State unknown' : r.state}</small
                      >
                    </td>
                    <td>${estimated(r.amount)}</td>
                    <td>${r.share == null ? '—' : formatShare(r.share)}</td>
                    <td>
                      <span
                        class="chip"
                        title=${r.unpriced_requests ? r.unpriced_requests + ' requests had no price' : ''}
                        >${r.status}</span
                      >
                    </td>
                  </tr>
                  ${
                    this.selected === r.key
                      ? html`<tr class="detail">
                          <td colspan="4">${this.breakdown()}</td>
                        </tr>`
                      : nothing
                  }`
            )}
            <tr>
              <td>
                No pull request<small
                  >Work that named no pull request. It stays in the
                  total.</small
                >
              </td>
              <td>${estimated(page.no_pull_request.amount)}</td>
              <td>
                ${page.no_pull_request.share == null ? '—' : formatShare(page.no_pull_request.share)}
              </td>
              <td></td>
            </tr>
          </tbody>
        </table>
      </section>`;
  }
  render() {
    const p = this.page;
    return html`${
      this.names
        ? html`<div class="tools">
            <select
              aria-label="State"
              @change=${(e: Event) => {
                this.filter = (e.target as HTMLSelectElement).value;
                this.reset();
              }}
            >
              <option value="">All states</option>
              <option value="merged">Merged</option>
              <option value="open">Open</option>
              <option value="closed">Closed</option>
            </select>
            <select
              aria-label="Sort pull requests"
              @change=${(e: Event) => {
                this.sort = (e.target as HTMLSelectElement).value;
                this.reset();
              }}
            >
              <option value="amount">Highest first</option>
              <option value="merged_at">Merge date</option>
            </select>
            <span class="grow meta"
              >${p ? `${p.total ? this.offset + 1 : 0} to ${this.offset + p.rows.length} of ${p.total} ${p.total === 1 ? 'pull request' : 'pull requests'}` : ''}</span
            >
            <button
              ?disabled=${!this.offset}
              @click=${() => {
                this.offset -= 50;
                void this.loadPage();
              }}
            >
              Previous
            </button>
            <button
              ?disabled=${!p || this.offset + 50 >= p.total}
              @click=${() => {
                this.offset += 50;
                void this.loadPage();
              }}
            >
              Next
            </button>
          </div>`
        : nothing
    }
    ${this.card()}${this.table()}`;
  }
}
