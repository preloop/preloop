import { pageFrameStyles } from '../../styles/page-frame';
import { disclose } from '../../console-motion';
import { pinControl, readPinOptions } from '../../components/pin-view';
import '../../components/console-route-skeleton';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { fetchWithAuth } from '../../api';
import { REST_API_PREFIX } from '../../api-path';
import { type ConsoleSession } from '../../console-session';
import { type ConsolePager } from '../../console-paging';
import { readStatus, type ConsoleReadCache } from '../../console-read-cache';
import { pressConsoleLink } from '../../console-transition';
import { type ListAnchor } from '../../components/console-windowed-list';
import {
  outcomeLabel,
  sampleSentence,
} from '../../components/what-this-allows';
import { hasPermission } from '../../permissions';
import { pageTitle } from '../../utils/page-title';
import consoleStyles from '../../styles/console-styles.css?inline';
import { statusBadge } from '../../utils/status-badge';
import { formatRelativeTime, formatLocalDateTime } from '../../utils/date';
import { decisionRoute } from './flows-route';
import {
  decisionStyles,
  decisionVisit,
  defaults,
  proposalsPager,
  proposalPath,
  readDecision,
  retries,
  type FlowDecisionList,
  type Summary,
  type Totals,
} from './flow-decisions';
import {
  fieldLabels,
  format,
  metricFormat,
  type Proposal,
} from './proposal-fields';

const states: Record<string, string> = {
  pending: 'Waiting',
  applied: 'Applied',
  rejected: 'Rejected',
  stale: 'Stale',
  accepted: 'Applied',
};
const stamp = (time: string) =>
  html`<time datetime=${time} title=${formatLocalDateTime(time)}
    >${formatRelativeTime(time)}</time
  >`;
const position = new WeakMap<
  ConsoleReadCache,
  {
    visit: string;
    anchor?: ListAnchor;
    filters: typeof defaults;
    range: string;
    target: string;
  }
>();
const detailKey = (digest: string) => ({
  resource: 'proposal-detail',
  filters: { digest },
});

@customElement('proposal-queue')
export class ProposalQueue extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  private visit = '';
  @state() private filters = { ...defaults };
  @state() private showFilters = false;
  @state() private range = '';
  @state() private target = '';
  @state() private denied = false;
  @state() private selected = '';
  @state() private proposal?: Proposal;
  @state() private checking = false;
  @state() private problem = '';
  @state() private saving = '';
  @state() private receipt?: Proposal;
  @state() private conflict = '';
  private pager?: ConsolePager<Summary>;
  private notes = new Map<string, string>();
  private timer?: number;
  private loaded?: Promise<void>;
  private unsubscribe?: () => void;
  private detail?: AbortController;
  private restore?: ListAnchor;

  private get list(): FlowDecisionList | null {
    return this.renderRoot?.querySelector('flow-decision-list');
  }
  private get edit(): boolean {
    return (
      hasPermission(this.session.permissions, 'edit_flows') && !this.denied
    );
  }
  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Proposals');
    const cache = this.session.cache;
    this.unsubscribe = cache.onDispose(() => this.revoke());
    if (
      cache.disposed ||
      !hasPermission(this.session.permissions, 'view_flows')
    ) {
      this.revoke();
      return;
    }
    this.visit = decisionVisit();
    const saved = position.get(cache);
    const o = readPinOptions('proposals');
    this.range = o.days || '';
    this.filters = {
      ...defaults,
      status: o.status === 'all' ? '' : o.status || 'pending',
      group: o.group === 'true',
      order: o.order || 'pending',
      since: this.range
        ? new Date(Date.now() - Number(this.range) * 86400000).toISOString()
        : '',
    };
    const flow = new URLSearchParams(location.search).get('flow_id');
    if (saved && saved.visit === this.visit) {
      this.filters = saved.filters;
      this.range = saved.range;
      this.target = saved.target;
      this.restore = saved.anchor;
    } else if (flow && /^[a-f0-9-]{36}$/i.test(flow)) {
      this.filters = { ...this.filters, flow_id: flow };
      this.target = 'Selected flow';
    }
    this.start();
  }
  disconnectedCallback(): void {
    if (!this.denied)
      position.set(this.session.cache, {
        visit: this.visit,
        anchor: this.list?.anchor(),
        filters: this.filters,
        range: this.range,
        target: this.target,
      });
    this.unsubscribe?.();
    this.stop();
    this.notes.clear();
    super.disconnectedCallback();
  }
  private stop(): void {
    clearTimeout(this.timer);
    this.detail?.abort();
    this.pager?.disconnect();
    this.pager = undefined;
  }
  private revoke(): void {
    this.stop();
    this.denied = true;
    this.proposal = this.receipt = undefined;
    this.selected =
      this.saving =
      this.target =
      this.conflict =
      this.problem =
        '';
    this.notes.clear();
    this.filters = { ...defaults };
    position.delete(this.session.cache);
  }
  private start(): void {
    if (this.denied || this.session.cache.disposed) return;
    const anchor = this.restore;
    this.restore = undefined;
    const pager = proposalsPager(this.session.cache, this.filters, () =>
      this.requestUpdate()
    );
    this.pager = pager;
    this.loaded = pager.refresh(!!anchor);
    if (anchor) void this.updateComplete.then(() => this.list?.restore(anchor));
  }
  private apply(change: Partial<typeof defaults>, defer = false): void {
    if (this.saving) return;
    this.stop();
    this.close();
    this.filters = { ...this.filters, ...change };
    this.receipt = undefined;
    if (defer) this.timer = window.setTimeout(() => this.start(), 220);
    else this.start();
  }
  private close(): void {
    this.detail?.abort();
    this.selected = '';
    this.proposal = undefined;
    this.problem = '';
    this.conflict = '';
    this.checking = false;
  }
  private read(digest: string, signal?: AbortSignal) {
    return this.session.cache.read(
      detailKey(digest),
      async (request) => {
        const value = await readDecision<Proposal>(
          proposalPath + '/' + encodeURIComponent(digest),
          request
        );
        if (value.digest !== digest) throw new Error('Proposal changed');
        return value;
      },
      signal
    );
  }
  private warm(digest: string): void {
    if (!this.denied && !this.saving && this.selected !== digest)
      void this.read(digest).refresh.catch(() => undefined);
  }
  private async open(digest: string, force = false): Promise<void> {
    if (this.denied || this.saving) return;
    if (this.selected === digest && !force) {
      this.close();
      return;
    }
    this.close();
    this.selected = digest;
    this.receipt = undefined;
    const request = new AbortController();
    this.detail = request;
    const { hit, refresh } = this.read(digest, request.signal);
    this.proposal = hit?.value;
    this.checking = true;
    try {
      const data = await refresh;
      if (!request.signal.aborted) {
        this.proposal = data;
        if (data.status !== 'pending' && this.notes.has(digest)) {
          this.receipt = data;
          this.close();
          void this.pager?.refresh();
        }
      }
    } catch (error) {
      if (request.signal.aborted) return;
      if ([401, 403, 404].includes(readStatus(error) ?? 0)) {
        this.proposal = undefined;
        this.notes.delete(digest);
        this.session.cache.invalidate(
          'proposal-detail',
          'flow-proposals',
          'flow-proposals.count'
        );
        void this.pager?.refresh();
      }
      this.problem =
        'Evidence could not be verified.' +
        (this.proposal && hit
          ? ' Showing data from ' +
            formatRelativeTime(new Date(hit.savedAt).toISOString()) +
            '.'
          : '');
    } finally {
      if (!request.signal.aborted) this.checking = false;
    }
  }
  private async next(): Promise<void> {
    if (this.saving || this.denied) return;
    if (
      this.filters.group ||
      this.filters.status !== 'pending' ||
      this.filters.order !== 'pending'
    ) {
      this.apply({ group: false, status: 'pending', order: 'pending' });
      await this.loaded;
    }
    const pager = this.pager;
    if (!pager) return;
    const index = pager.rows.findIndex((row) => row.id === this.selected) + 1;
    if (index >= pager.rows.length && pager.hasMore) await pager.loadMore();
    if (this.pager !== pager) return;
    const row = pager.rows[index] ?? pager.rows[0];
    if (!row) return;
    void this.open(row.id, true);
    await this.list?.restore({ id: row.id, focus: row.id, offset: 0 });
  }
  private async decide(
    digest: string,
    decision: 'accept' | 'reject'
  ): Promise<void> {
    const proposal = this.proposal;
    if (
      this.saving ||
      this.checking ||
      this.problem ||
      !this.edit ||
      !proposal ||
      proposal.digest !== digest ||
      this.selected !== digest ||
      proposal.status !== 'pending' ||
      (decision === 'accept' && !proposal.can_apply)
    )
      return;
    const note = this.notes.get(digest)?.trim();
    if (!note) {
      this.conflict = 'Enter a decision note.';
      this.list?.shadowRoot?.querySelector('textarea')?.focus();
      return;
    }
    this.saving = decision;
    this.conflict = '';
    this.receipt = undefined;
    const cache = this.session.cache;
    let refused = false;
    try {
      const result = await fetchWithAuth(
        REST_API_PREFIX + proposalPath + '/' + digest + '/decision',
        {
          method: 'POST',
          passive: true,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ note, decision }),
          signal: AbortSignal.timeout(20000),
        }
      );
      if ([401, 403].includes(result.status)) {
        cache.dispose();
        return;
      }
      refused = !result.ok;
    } catch {
      /* Read the durable decision before allowing another attempt. */
    }
    if (cache.disposed) return;
    cache.invalidate(
      'proposal-detail',
      'flow-proposals',
      'flow-proposals.count',
      'flows',
      'flows.count',
      'home'
    );
    if (!this.isConnected) return;
    try {
      const recorded = await this.read(digest, this.detail?.signal).refresh;
      if (this.denied || !this.isConnected) return;
      if (recorded.status === 'pending') {
        this.proposal = recorded;
        this.conflict = refused
          ? 'This proposal changed. Review again.'
          : 'No decision recorded. Review again.';
      } else {
        this.receipt = recorded;
        this.close();
        if (
          !refused &&
          recorded.status ===
            (decision === 'accept' ? 'applied' : 'rejected') &&
          recorded.note === note
        )
          this.notes.delete(digest);
        else
          this.conflict =
            'This proposal changed. Review the recorded decision.';
        await this.updateComplete;
        this.renderRoot.querySelector<HTMLElement>('.receipt')?.focus();
      }
    } catch (error) {
      if (readStatus(error) === 404) {
        this.notes.delete(digest);
        this.close();
      } else if (!this.denied) {
        this.proposal = undefined;
        this.problem =
          'Decision unconfirmed. Read the proposal again before retrying.';
      }
    } finally {
      this.saving = '';
      if (!this.problem) void this.pager?.refresh();
    }
  }

  private renderReceipt(p: Proposal): unknown {
    const revision = p.applied_revision;
    return html`<div class="stack">
      <strong
        >${p.status === 'applied' ? html`Applied to <a href=${'/console/flows/' + p.document.flow_id + '?revision=' + revision}>${p.flow_name} · Revision ${revision}</a>` : p.status === 'rejected' ? 'Rejected. The flow was unchanged.' : 'Stale. The flow was unchanged.'}
        ${p.decided_at ? stamp(p.decided_at) : nothing}</strong
      >
      ${
        p.status === 'applied' &&
        p.current_revision != null &&
        revision !== p.current_revision
          ? html`<p>
              This receipt records an earlier revision.
              <a href=${'/console/flows/' + p.document.flow_id}
                >Open current flow</a
              >
            </p>`
          : nothing
      }
      <p>Decision note · ${p.note ?? 'No note recorded'}</p>
      ${this.notes.has(p.digest) ? html`<label>Your unsent note<textarea readonly .value=${this.notes.get(p.digest)!}></textarea></label>` : nothing}
    </div>`;
  }
  private renderDetail(row: Summary): unknown {
    const p = this.proposal;
    const doc = p?.document;
    const e = doc?.evidence;
    return html`<div class="detail stack" aria-busy=${this.checking}>
      ${this.problem ? html`<p role="alert">${this.problem} <button @click=${() => this.open(row.id, true)}>Retry</button></p>` : nothing}
      ${
        !p || !doc
          ? this.problem
            ? nothing
            : html`<span class="placeholder short" data-skeleton-row></span
                ><span class="placeholder"></span>`
          : html` <div>
                <a
                  href=${'/console/flows/' + doc.flow_id}
                  @pointerdown=${pressConsoleLink}
                  >${p.flow_name}</a
                >
                · Base revision ${doc.base_revision} · Current revision
                ${p.current_revision ?? 'unknown'}
                ${doc.proposer_flow_id ? html`<div>Proposed by <a href=${'/console/flows/' + doc.proposer_flow_id}>${p.source_name || 'Reviewing flow'}</a>${p.source_revision ? ' · Revision ' + p.source_revision : ''} ${doc.proposer_execution_id ? html` · <a href=${'/console/runs/' + doc.proposer_execution_id}>Source run</a>` : nothing}</div>` : nothing}
              </div>
              ${doc.diff.map(
                (d) =>
                  html`<section class="stack">
                    <h3>${fieldLabels[d.field] ?? d.field}</h3>
                    <div class="diff">
                      <div>
                        <strong>Before</strong>
                        <pre>
${d.before == null ? 'Not set' : format(d.before)}</pre>
                      </div>
                      <div>
                        <strong>After</strong>
                        <pre>
${d.after == null ? 'Not set' : format(d.after)}</pre>
                      </div>
                    </div>
                  </section>`
              )}
              <section>
                <h3>Evidence</h3>
                ${
                  e?.start
                    ? html`<p>
                        ${e.runs} runs · ${e.start.slice(0, 10)} to
                        ${e.end?.slice(0, 10)} UTC
                        ${e.metric && e.metric !== 'runs' ? ' · ' + e.metric.replace(/_/g, ' ') + ' = ' + (e.value == null ? 'Unknown' : metricFormat.format(e.value)) : nothing}
                      </p>`
                    : html`<p>
                        Historical proposal with caller-reported evidence.
                      </p>`
                }
                ${e?.execution_ids?.map((id, i) => html`<a href=${'/console/runs/' + id} @pointerdown=${pressConsoleLink}>Open run ${i + 1}</a> `)}
                <p>
                  <strong
                    >Expected in ${doc.evaluation_window_days} days</strong
                  >
                  · ${doc.expected_outcome}
                </p>
              </section>
              ${
                p.status !== 'pending'
                  ? this.renderReceipt(p)
                  : html`
                      ${!p.can_apply ? html`<p role="status">Evidence missing or stale. <a href=${'/console/flows/' + doc.flow_id}>Inspect current revision</a></p>` : nothing}
                      ${
                        doc.access_changes?.length
                          ? html`<section>
                              <h3>What this allows</h3>
                              ${
                                !this.checking &&
                                !this.problem &&
                                p.samples?.length
                                  ? p.samples.map((sample) => {
                                      const sentence = sampleSentence(
                                        sample,
                                        p.flow_name
                                      );
                                      return html`<p>
                                        ${statusBadge(outcomeLabel(sample.preview.outcome), sample.preview.outcome === 'allowed' ? 'success' : sample.preview.outcome === 'approval_required' ? 'warning' : 'neutral')}
                                        ${sentence.action} ${sentence.rest}
                                      </p>`;
                                    })
                                  : 'Cannot tell yet. The flow’s access could not be verified.'
                              }
                            </section>`
                          : nothing
                      }
                      ${
                        !this.edit
                          ? html`<p>
                              Only an authorized person may decide. Ask an admin
                              for access.
                            </p>`
                          : html` <section class="stack">
                              <label
                                >Decision note<textarea
                                  rows="2"
                                  required
                                  maxlength="2000"
                                  placeholder="Explain your decision"
                                  ?disabled=${!!this.saving}
                                  .value=${this.notes.get(p.digest) ?? ''}
                                  @input=${(event: Event) => this.notes.set(p.digest, (event.target as HTMLTextAreaElement).value)}
                                ></textarea>
                              </label>
                              <p>
                                Accepting applies these fields to future runs of
                                this flow.
                              </p>
                              ${this.conflict ? html`<p role="alert">${this.conflict}</p>` : nothing}
                              <div class="actions">
                                <button
                                  value="reject"
                                  ?disabled=${!!this.problem || !!this.saving || this.checking}
                                  @click=${() => this.decide(p.digest, 'reject')}
                                >
                                  ${this.saving === 'reject' ? 'Rejecting…' : 'Reject'}
                                </button>
                                <button
                                  value="accept"
                                  ?disabled=${!!this.problem || !!this.saving || this.checking || !p.can_apply}
                                  @click=${() => this.decide(p.digest, 'accept')}
                                >
                                  ${this.saving === 'accept' ? 'Applying…' : 'Accept and apply'}
                                </button>
                              </div>
                            </section>`
                      }
                    `
              }`
      }
    </div>`;
  }
  private row(row: Summary): unknown {
    const group = this.filters.group;
    const open = !group && this.selected === row.id;
    const status = open && this.proposal ? this.proposal.status : row.status;
    return html`<button
        class="entry"
        aria-expanded=${open}
        ?disabled=${!!this.saving}
        @focus=${() => !group && this.warm(row.id)}
        @pointerenter=${() => !group && this.warm(row.id)}
        @click=${() => {
          if (group) {
            this.target = row.flow_name;
            this.apply({ group: false, flow_id: row.id });
          } else void this.open(row.id);
        }}
      >
        <sl-icon name=${open ? 'chevron-down' : 'chevron-right'}></sl-icon>
        <span class="name-block">
          <strong class="single">${group ? row.flow_name : row.reason}</strong>
          <span class="meta single"
            >${group ? row.matched + ' proposals' : html`${row.flow_name} · ${stamp(row.created_at!)}`}</span
          >
        </span>
        ${group ? statusBadge(row.pending + ' waiting', row.pending ? 'warning' : 'neutral') : statusBadge(states[status!] ?? status!, status === 'pending' ? 'warning' : status === 'applied' ? 'success' : 'neutral')}
      </button>
      ${disclose(open, () => this.renderDetail(row))}`;
  }
  /** Only the default Waiting filter narrows a list that has history. */
  private waitingOnly(): boolean {
    const f = this.filters;
    return (
      f.status === 'pending' &&
      !f.q &&
      !f.flow_id &&
      !f.since &&
      !f.group &&
      !this.range
    );
  }
  private controls(): unknown {
    const f = this.filters;
    return html`<div slot="filters" class="controls actions page-bar">
      <input
        type="search"
        placeholder="Find a proposal"
        aria-label="Find a proposal"
        maxlength="200"
        .value=${f.q}
        ?disabled=${!!this.saving}
        @input=${(e: Event) => this.apply({ q: (e.target as HTMLInputElement).value }, true)}
      />
      <button
        class="filter-toggle"
        aria-expanded=${this.showFilters}
        aria-controls="proposal-choices"
        @click=${() => (this.showFilters = !this.showFilters)}
      >
        <sl-icon name="sliders"></sl-icon>
        Filters${f.status !== 'pending' || this.range || this.target || f.order !== 'pending' || f.group ? ' · On' : ''}
      </button>
      <div
        id="proposal-choices"
        class=${'options actions ' + (this.showFilters ? 'shown' : '')}
      >
        <select
          aria-label="Status"
          ?disabled=${!!this.saving}
          @change=${(e: Event) => this.apply({ status: (e.target as HTMLSelectElement).value })}
        >
          ${['pending', 'applied', 'rejected', 'stale', ''].map((s) => html`<option value=${s} ?selected=${s === f.status}>${states[s] ?? 'All states'}</option>`)}
        </select>
        <select
          aria-label="Time"
          ?disabled=${!!this.saving}
          @change=${(e: Event) => {
            this.range = (e.target as HTMLSelectElement).value;
            this.apply({
              since: this.range
                ? new Date(
                    Date.now() - Number(this.range) * 86400000
                  ).toISOString()
                : '',
            });
          }}
        >
          ${['', '1', '7', '30', '90'].map((days) => html`<option value=${days} ?selected=${days === this.range}>${days ? (days === '1' ? 'Last 24 hours' : 'Last ' + days + ' days') : 'All time'}</option>`)}
        </select>
        ${
          !f.group
            ? html`<select
                aria-label="Sort by"
                ?disabled=${!!this.saving}
                @change=${(e: Event) => this.apply({ order: (e.target as HTMLSelectElement).value })}
              >
                ${Object.entries({ pending: 'Waiting first', newest: 'Newest', oldest: 'Oldest', flow: 'Flow name' }).map(([v, label]) => html`<option value=${v} ?selected=${f.order === v}>${label}</option>`)}
              </select>`
            : nothing
        }
        ${
          this.target
            ? html`<button
                ?disabled=${!!this.saving}
                @click=${() => {
                  this.target = '';
                  this.apply({ flow_id: '' });
                }}
              >
                ${this.target}
                <sl-icon name="x-lg" label="Clear flow"></sl-icon>
              </button>`
            : html`<button
                aria-pressed=${f.group}
                ?disabled=${!!this.saving}
                @click=${() => this.apply({ group: !f.group })}
              >
                ${f.group ? 'All proposals' : 'Group by flow'}
              </button>`
        }
      </div>
      ${pinControl('proposals', { status: f.status || 'all', group: f.group, days: this.range, order: f.order, flow_id: f.flow_id })}
      <span class="waiting"
        >${this.pager?.count?.total ? statusBadge((this.pager.count as Totals).pending.toLocaleString() + ' waiting', (this.pager.count as Totals).pending ? 'warning' : 'neutral') : nothing}</span
      >
    </div>`;
  }
  render(): unknown {
    const pager = this.pager;
    const empty = pager?.ready && !pager.rows.length;
    const shape = decisionRoute(true, this.session.permissions);
    const none = empty && pager?.count?.total === 0;
    return html`<console-route-skeleton
      .shape=${{ ...shape, columns: undefined, noun: this.filters.group ? 'flows' : 'proposals' }}
      .count=${pager?.count}
      .busy=${!this.denied && !pager?.count && !pager?.countFailed}
      .empty=${this.denied}
    >
      ${
        this.denied
          ? html`<p role="alert">
              Proposals are outside your access. Ask an admin for access.
            </p>`
          : html`
              <button
                class="primary"
                slot="actions"
                ?disabled=${!!this.saving || !pager?.ready || none}
                @click=${this.next}
              >
                Review next
              </button>
              ${this.controls()}
              ${this.receipt ? html`<div class="receipt surface" tabindex="-1" role="status">${this.conflict}${this.renderReceipt(this.receipt)}</div>` : nothing}
              ${pager ? retries(pager, 'Proposals') : nothing}
              ${
                empty
                  ? html`<p class="empty surface">
                      ${
                        none
                          ? html`Suggested flow changes appear here for a person
                              to decide.
                              <a href="/console/flows">Open Flows</a>`
                          : this.waitingOnly()
                            ? html`Nothing is waiting for a decision.
                                <button
                                  @click=${() => this.apply({ status: '' })}
                                >
                                  Show decided proposals
                                </button>`
                            : html`No matching proposals.
                                <button
                                  @click=${() => {
                                    this.range = this.target = '';
                                    this.apply({ ...defaults, status: '' });
                                  }}
                                >
                                  Clear filters
                                </button>`
                      }
                    </p>`
                  : !pager?.ready && pager?.pageFailed
                    ? nothing
                    : keyed(
                        pager,
                        html`<flow-decision-list
                          label="Proposals"
                          .rows=${pager?.rows ?? []}
                          .loading=${!pager?.ready}
                          .count=${pager?.count}
                          .present=${(row: Summary) => ({ id: row.id, content: this.row(row) })}
                          .more=${pager?.hasMore && !pager?.pageFailed}
                          .fetching=${pager?.loading}
                          @load-more=${() => pager?.loadMore()}
                        ></flow-decision-list>`
                      )
              }
            `
      }
    </console-route-skeleton>`;
  }
  static styles = [
    unsafeCSS(consoleStyles),
    decisionStyles,
    css`
      .waiting {
        min-width: 7rem;
      }
      .filter-toggle {
        display: none;
      }
      .options {
        display: contents;
      }
      :host {
        container-type: inline-size;
      }
      @container (max-width:59rem) {
        .filter-toggle {
          display: inline-flex;
        }
        .options {
          display: none;
        }
        .options.shown {
          display: flex;
          order: 5;
          flex: 1 1 100%;
        }
        .options.shown select {
          min-width: 8rem;
          flex: 1;
        }
      }
      .controls {
        flex: 1;
        min-width: 0;
      }
      .controls input {
        flex: 1 1 12rem;
        max-width: 28rem;
      }
      .controls select {
        width: auto;
      }
      .receipt {
        margin-bottom: var(--sl-spacing-medium);
      }
      .empty {
        text-align: center;
      }
      flow-decision-list {
        --console-list-height: max(22rem, calc(100dvh - 19rem));
      }
      @media (max-width: 767px) {
        .controls {
          flex-basis: 100%;
        }
        .controls input {
          max-width: none;
        }

        flow-decision-list {
          --console-list-height: 65dvh;
        }
      }
    `,
    pageFrameStyles,
  ];
}
