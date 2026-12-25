import { consoleHref } from '../console-route-aliases';
import { css, html, LitElement, nothing, type PropertyValues } from 'lit';
import { repeat } from 'lit/directives/repeat.js';
import { customElement, property, state } from 'lit/decorators.js';
import {
  getAccountRuntimeSessionDetail,
  getAccountRuntimeSessions,
  getUserProfile,
} from '../api';
import { isNewConsole } from '../utils/console-preferences';
import { formatRelativeTime } from '../utils/date';
import { hasPermission, type UserPermissions } from '../permissions';
import type { RuntimeSessionModelUsage, RuntimeSessionSummary } from '../types';
import {
  sessionPosition,
  runtimeSessionPathRedirect,
} from '../utils/runtime-session-route';
import { SessionCostAccess } from '../controllers/session-cost-access';
import {
  formatCost,
  sessionCost,
  sessionCostWithheld,
} from '../utils/session-observer';
import '../views/authed/worker-results-view';

const pageSize = 10;

/** One row per authorized session. A conversation reference isn't a session id. */
@customElement('run-investigation')
export class RunInvestigation extends LitElement {
  @property() executionId = '';
  @property({ type: Boolean }) hideCost = false;
  @property({ attribute: false }) session?: RuntimeSessionSummary;
  @state() private permissions: UserPermissions = [];
  @state() private rows: RuntimeSessionSummary[] = [];
  @state() private loading = false;
  @state() private failed = false;
  @state() private more = false;
  private readonly costs = new SessionCostAccess(this);
  // A new summary for the same id supersedes both cached and pending splits.
  private spend = new WeakMap<
    RuntimeSessionSummary,
    RuntimeSessionModelUsage[] | 'failed' | null
  >();
  private refused = new WeakSet<RuntimeSessionSummary>();
  @state() private originRun?: string;
  private expandedWorkers = new Set<string>();
  private generation = 0;
  private offset = 0;
  private requestedOffset = 0;

  static styles = css`
    :host {
      display: block;
      min-width: 0;
    }

    section {
      border: 1px solid var(--sl-color-neutral-200);
      border-radius: 8px;
      margin-block: 8px;
      font-size: 0.875rem;
    }
    header,
    article {
      display: flex;
      align-items: center;
      gap: 8px 18px;
      flex-wrap: wrap;
      padding: 9px 14px;
    }
    header {
      background: var(--sl-color-neutral-50);
      border-radius: 8px 8px 0 0;
    }
    article {
      border-top: 1px solid var(--sl-color-neutral-200);
      overflow-wrap: anywhere;
    }
    article.current {
      box-shadow: inset 3px 0 var(--sl-color-primary-600);
    }
    .identity {
      flex: 1 1 14rem;
      min-width: 0;
    }
    small {
      color: var(--sl-color-neutral-700);
      margin-left: 6px;
      font-variant-numeric: tabular-nums;
    }
    a,
    button,
    summary {
      color: var(--sl-color-primary-700);
      cursor: pointer;
      text-underline-offset: 3px;
    }
    button {
      background: none;
      border: none;
      font: inherit;
      padding: 8px 14px;
    }
    details[open] {
      width: 100%;
    }
    worker-results-view {
      margin-top: 8px;
    }
    .rows {
      max-height: min(36vh, 26rem);
      overflow: auto;
    }
    @media (max-width: 600px) {
      .identity {
        flex-basis: 100%;
      }
      article {
        gap: 10px 16px;
      }
    }
  `;

  protected willUpdate(changed: PropertyValues<this>): void {
    if (this.hideCost || !this.costs.allowed) this.spend = new WeakMap();
    if (
      changed.has('executionId') ||
      (changed.has('session') &&
        this.session?.id !== changed.get('session')?.id)
    ) {
      this.rows = [];
      this.originRun = undefined;
      this.expandedWorkers.clear();
      this.spend = new WeakMap();
      this.permissions = [];
      this.offset = 0;
      const start = Number(
        new URLSearchParams(location.search).get('sessionOffset')
      );
      this.requestedOffset =
        Number.isSafeInteger(start) && start > 0 && start % pageSize === 0
          ? start
          : 0;
      this.more = false;
      void this.load();
    }
  }

  /** Membership comes from the execution filter. The summary can name a different run. */
  private async linkedSession(
    run: string,
    id: string
  ): Promise<RuntimeSessionSummary | undefined> {
    const page = await getAccountRuntimeSessions({
      flowExecutionId: run,
      query: id,
      startDate: new Date(0).toISOString(),
      limit: 100,
    });
    return page.items.find((item) => item.id === id);
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    this.loading = true;
    this.failed = false;
    try {
      const profile = await getUserProfile();
      if (generation !== this.generation || !profile) return;
      this.permissions =
        profile.permissions === null || Array.isArray(profile.permissions)
          ? profile.permissions
          : [];
      if (!hasPermission(this.permissions, 'view_runtime_sessions')) return;
      if (this.session) {
        const params = new URLSearchParams(location.search);
        const run = params.get('runId');
        if (
          run &&
          params.get('sessionId') === this.session.id &&
          hasPermission(this.permissions, 'view_flows')
        ) {
          const known =
            run === this.session.flow_execution_id ||
            (this.session.session_source_type === 'flow_execution' &&
              run === this.session.session_source_id);
          const match =
            known ||
            (await this.linkedSession(run, this.session.id).catch(
              () => undefined
            ));
          if (generation !== this.generation) return;
          if (match) this.originRun = run;
        }
        this.loading = false;
        await this.updateComplete;
        this.restoreLink();
        return;
      }
      if (!this.executionId) return;
      const params = new URLSearchParams(location.search);
      const page = await getAccountRuntimeSessions({
        flowExecutionId: this.executionId,
        startDate: new Date(0).toISOString(),
        limit: pageSize,
        offset: this.requestedOffset,
      });
      if (generation !== this.generation) return;
      const matches = page.items;
      this.offset = this.requestedOffset;
      this.rows = matches;
      this.spend = new WeakMap();
      this.more =
        page.items.length > 0 &&
        (page.has_more ?? this.offset + page.items.length < (page.total ?? 0));
      // A linked session can be older than the first page. Never trust a
      // query parameter to associate a different run's evidence.
      const id = params.get('sessionId');
      if (
        !this.offset &&
        id &&
        /^[a-zA-Z0-9_-]+$/.test(id) &&
        !matches.some((row) => row.id === id)
      ) {
        const pinned = await this.linkedSession(this.executionId, id);
        if (generation !== this.generation) return;
        if (pinned) this.rows = [pinned, ...matches];
      }
      await this.updateComplete;
      this.restoreLink();
    } catch {
      if (generation === this.generation) {
        this.failed = true;
        this.spend = new WeakMap();
      }
    } finally {
      if (generation === this.generation) this.loading = false;
    }
  }

  private changePage(offset: number): void {
    this.requestedOffset = offset;
    const url = new URL(location.href);
    if (offset) url.searchParams.set('sessionOffset', String(offset));
    else url.searchParams.delete('sessionOffset');
    history.replaceState(history.state, '', url);
    void this.load();
  }

  private rememberLink(event: MouseEvent): void {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey ||
      event.button !== 0
    )
      return;
    const link = event.currentTarget as HTMLAnchorElement;
    const url = new URL(location.href);
    const id = link.closest('article')?.dataset.session;
    if (this.executionId && id) {
      url.searchParams.set('sessionId', id);
    }
    history.replaceState(
      { ...history.state, investigationLink: link.href },
      '',
      url
    );
  }

  private restoreLink(): void {
    const href = history.state?.investigationLink;
    if (!href || !this.isConnected) return;
    const selected = new URLSearchParams(location.search).get('sessionId');
    const link = Array.from(this.renderRoot.querySelectorAll('a')).find(
      (a) =>
        a.href === href &&
        (!selected || a.closest('article')?.dataset.session === selected)
    );
    if (link) {
      const details = link.closest('details');
      if (details) details.open = true;
      link.focus({ preventScroll: true });
      link.scrollIntoView({ block: 'nearest' });
      history.replaceState({ ...history.state, investigationLink: null }, '');
    }
  }

  /** Read the model split only on explicit expansion, scoped to this row. */
  private async loadSpend(row: RuntimeSessionSummary): Promise<void> {
    const { id } = row;
    const spend = this.spend;
    if (
      this.hideCost ||
      !this.costs.allowed ||
      sessionCostWithheld(row) ||
      this.refused.has(row) ||
      spend.has(row) ||
      !hasPermission(this.permissions, 'view_cost')
    )
      return;
    spend.set(row, null);
    try {
      if (!/^[a-zA-Z0-9_-]+$/.test(id)) throw new Error('Not a session id');
      const detail = await getAccountRuntimeSessionDetail(id);
      if (
        this.hideCost ||
        !this.costs.allowed ||
        this.spend !== spend ||
        !this.isConnected ||
        !(this.session ? this.session === row : this.rows.includes(row))
      )
        return;
      if (detail.session.id !== id) throw new Error('Session mismatch');
      if (sessionCostWithheld(detail.session)) {
        this.refused.add(row);
        this.dispatchEvent(
          new CustomEvent('session-cost-withheld', { detail: id })
        );
      } else {
        spend.set(row, detail.usage_by_model);
      }
    } catch {
      spend.set(row, 'failed');
    }
    if (this.spend === spend) this.requestUpdate();
  }

  private modelSpend(row: RuntimeSessionSummary) {
    const models = this.spend.get(row);
    // Nothing was read yet, or the read is on its way. Neither is a failure.
    if (!models) return html`<p role="status">Loading model spend…</p>`;
    if (models === 'failed')
      return html`<p>
        Model spend unavailable.
        <button
          @click=${() => {
            this.spend.delete(row);
            void this.loadSpend(row);
            this.requestUpdate();
          }}
        >
          Retry
        </button>
      </p>`;
    if (!models.length) return html`<p>No model breakdown recorded.</p>`;
    return html`<ul>
      ${models.map((model) => {
        const cost = sessionCost(model);
        const label = sessionCostWithheld(model)
          ? 'Withheld'
          : cost === null
            ? 'Unknown'
            : formatCost(cost) + ' est.';
        return html`<li>
          ${model.model_alias || model.provider_name || 'Unknown model'} ·
          ${model.request_count} requests ·
          ${label}${model.unpriced_request_count ? ' (partly unpriced)' : ''}
        </li>`;
      })}
    </ul>`;
  }

  private row(row: RuntimeSessionSummary) {
    const amount = sessionCost(row);
    const showSpend =
      !this.hideCost &&
      !this.failed &&
      this.costs.allowed &&
      hasPermission(this.permissions, 'view_cost');
    const requests =
      row.total_requests == null
        ? nothing
        : html`<span
            >${row.total_requests} requests ·
            ${row.failed_requests ?? 'Unknown'} failed</span
          >`;
    const params = new URLSearchParams(location.search);
    const position = sessionPosition(
      row.id,
      this.session ? location.search : (params.get('position') ?? '')
    );
    const target = new URLSearchParams({ sessionId: row.id });
    if (position) target.set('position', position);
    const run =
      this.originRun ||
      (row.session_source_type === 'flow_execution'
        ? row.session_source_id
        : null) ||
      row.flow_execution_id;
    const sessionParams = new URLSearchParams(position);
    if (this.executionId) sessionParams.set('runId', this.executionId);
    const current =
      new URLSearchParams(location.search).get('sessionId') === row.id;
    const count = Object.values(row.artifact_counts ?? {}).reduce(
      (a, b) => a + b,
      0
    );
    return html`<article
      data-session=${row.id}
      class=${current ? 'current' : ''}
    >
      <div class="identity">
        ${
          this.session
            ? !this.loading &&
              run &&
              hasPermission(this.permissions, 'view_flows')
              ? html`<a
                  @click=${this.rememberLink}
                  href=${consoleHref('/console/flows/executions/' + encodeURIComponent(run) + '?' + target)}
                  >Run ${run}</a
                >`
              : html`Session ${row.id}`
            : html`<a
                @click=${this.rememberLink}
                href=${runtimeSessionPathRedirect(row.id, sessionParams.toString())}
                >${row.title || row.alias || (isNewConsole() ? 'Untitled session' : 'Session')}<small
                  >${isNewConsole() ? (row.started_at ? 'started ' + formatRelativeTime(row.started_at) : nothing) : row.id}</small
                ></a
              >`
        }
      </div>
      ${row.agent_id && hasPermission(this.permissions, 'view_agents') ? html`<a @click=${this.rememberLink} href=${'/console/agents/' + encodeURIComponent(row.agent_id)}>Agent · ${row.agent_name || (isNewConsole() ? 'name not recorded' : row.agent_id)}</a>` : nothing}
      ${
        row.supervision_state && !this.session
          ? html`<details
              @toggle=${(event: Event) => {
                if ((event.currentTarget as HTMLDetailsElement).open)
                  this.expandedWorkers.add(row.id);
                else this.expandedWorkers.delete(row.id);
                this.requestUpdate();
              }}
            >
              <summary>
                Worker · ${row.supervision_state.replace(/_/g, ' ')}
              </summary>
              ${this.openWorker(row)}
            </details>`
          : nothing
      }
      <a
        @click=${this.rememberLink}
        href=${consoleHref('/console/artifacts?' + target)}
        >Artifacts${count ? ' (' + count + ')' : ''}</a
      >
      ${
        showSpend
          ? sessionCostWithheld(row) || this.refused.has(row)
            ? html`${requests}<span>Spend · Withheld</span>`
            : row.total_requests === 0
              ? html`<span>No model use recorded</span>`
              : html`<details
                  @toggle=${(event: Event) => {
                    if ((event.currentTarget as HTMLDetailsElement).open) {
                      void this.loadSpend(row);
                      this.requestUpdate();
                    }
                  }}
                >
                  <summary>
                    Spend ·
                    ${amount === null ? 'Unknown' : formatCost(amount) + ' est.'}
                  </summary>
                  Estimated session usage · ${row.total_requests ?? 'Unknown'}
                  requests · ${row.failed_requests ?? 'Unknown'} failed
                  ${this.modelSpend(row)}
                  <a
                    @click=${this.rememberLink}
                    href=${consoleHref('/console/cost/spend?tab=sessions')}
                    >All session spend</a
                  >
                </details>`
          : requests
      }
    </article>`;
  }

  private openWorker(row: RuntimeSessionSummary) {
    return this.expandedWorkers.has(row.id)
      ? html`<worker-results-view .sessionId=${row.id}></worker-results-view>`
      : nothing;
  }

  protected render() {
    if (!hasPermission(this.permissions, 'view_runtime_sessions'))
      return nothing;
    const rows = this.session ? [this.session] : this.rows;
    if (!rows.length && !this.offset && !this.failed && !this.loading)
      return nothing;
    return html`<section aria-label="Run investigation">
      <header>
        <strong>${this.session ? 'Related activity' : 'Run sessions'}</strong>
        ${this.loading ? html`<span role="status">Loading sessions…</span>` : nothing}
      </header>
      <div class="rows">
        ${repeat(
          rows,
          (row) => row.id,
          (row) => this.row(row)
        )}
      </div>
      ${this.offset ? html`<button ?disabled=${this.loading} @click=${() => this.changePage(this.offset - pageSize)}>Previous sessions</button>` : nothing}
      ${this.failed ? html`<button @click=${this.load}>Sessions unavailable · Retry</button>` : this.more ? html`<button ?disabled=${this.loading} @click=${() => this.changePage(this.offset + pageSize)}>Next sessions</button>` : nothing}
    </section>`;
  }
}
