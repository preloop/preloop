import { selectArrowStyles } from '../styles/page-frame';
import { approvalRouteLabel } from '../utils/approval-route-label';
import { toolLabel } from '../utils/tool-label';
import { LitElement, html, nothing, css, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { type ConsoleSession } from '../console-session';
import { type ConsoleCount, type CursorPage } from '../console-paging';
import { type ConsoleRow } from './console-windowed-list';
import {
  Directory,
  request,
  toolsStyles,
  invalidateTools,
} from './tool-directory';
import { statusBadge } from '../utils/status-badge';

export const root = '/console/rules';
export const index = root + '/index';
export const directory = root + '/directory';
export type Action = 'require_approval' | 'deny' | 'allow';
export const actions: Record<Action, string> = {
  require_approval: 'Hold for approval',
  deny: 'Refuse',
  allow: 'Allow',
};
export interface Destination {
  id: string;
  name: string;
  webhook?: boolean;
  reviewers: string;
  ready: boolean;
  channel: string;
  required: number;
  default: boolean;
  timeout: number;
  unanswered: string;
  used: number | null;
  rules: string[];
  revision: string;
  fallback?: string;
}
export function workflowUsage(count: number | null): string {
  if (count == null) return 'Rule count unavailable.';
  return count === 1
    ? '1 rule uses this route.'
    : count.toLocaleString() + ' rules use this route.';
}

export interface Tool {
  inspection_profile?: 'cloudflare' | 'fetch' | 'unsupported' | null;
  id: string;
  name: string;
  revision: string;
  source: string;
  source_name: string;
  adapters: string[];
  fields: Record<string, string>;
  unavailable: boolean;
}
export interface Rule {
  caller?: import('../utils/rule-journey').CallerScope;
  rule_revision?: string;
  member_decides?: boolean;
  approval_behavior?: import('../api').ApprovalBehavior | null;
  id: string;
  description: string;
  condition_expression: string;
  action: Action;
  is_enabled: boolean;
  approval_workflow_id?: string;
}
export interface Detail {
  tool: Tool;
  rules: Rule[];
  case?: { id: string; time: string };
}
export interface Draft {
  member_decides?: boolean;
  approval_behavior?: import('../api').ApprovalBehavior | null;
  ids: string[];
  pattern: string;
  source: string;
  exclude: string[];
  original_revision?: string;
  before?: string;
  proposal_id?: string;
  rule_revision?: string;
  rule_id?: string;
  position?: number;
  workflow_id?: string;
  case_id?: string;
  agent_id?: string;
  member_id?: string;
  member_only?: boolean;
  agent_only: boolean;
  client_id?: string;
  widen: boolean;
  description: string;
  remove: boolean;
  /** Change the identical rules of the other tools as well. */
  copies?: boolean;
  /** With `copies`: leave every rule on or off as it is. */
  keep_enabled?: boolean;
  is_enabled: boolean;
  action: Action;
  condition_expression: string;
  samples: Record<string, unknown>[];
  sample_id?: string;
}
export interface Result {
  if_signed_in?: string;
  outcome: string;
  reason: string;
  workflow?: Destination;
  rule_id?: string;
  credential?: { preloop?: string; upstream?: { mode?: string } };
}
export interface Match {
  id: string;
  name: string;
  source_name: string;
  match: string;
  reason: string;
}
export interface Review extends CursorPage<Match> {
  route?: Destination;
  revision: string;
  comparison: { saved: Result; proposed: Result }[];
  order: string[];
  sample: string;
  sample_id: string;
}
export interface Counts extends ConsoleCount {
  revision: string;
  totals: Record<string, number>;
}

export function invalidateRules(session: ConsoleSession): void {
  session.cache.invalidate(
    index,
    index + '.count',
    directory,
    directory + '.count',
    root + '/detail',
    'native.defaults',
    '/policies/current',
    'inbox',
    'home'
  );
  invalidateTools(session.cache);
}
export function send<T>(
  path: string,
  data: unknown,
  signal?: AbortSignal
): Promise<T> {
  return request<T>(root + path, {
    method: 'POST',
    body: JSON.stringify(data),
    signal,
  });
}
/**
 * A workflow window in the largest whole unit: 86400 is "24 h", never
 * "1440 min", so the table reads like the seconds the form asks for (#3357).
 */
export function duration(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) return seconds / 3600 + ' h';
  return seconds % 60 === 0 ? seconds / 60 + ' min' : seconds + ' sec';
}
export function routeText(row: Destination): string {
  return (
    (row.reviewers || 'No eligible reviewer') +
    ' · ' +
    row.channel +
    ' · ' +
    row.unanswered +
    ' after ' +
    duration(row.timeout)
  );
}
export function effect(result: Result): unknown {
  const badge =
    result.outcome === 'allowed'
      ? statusBadge('Allowed', 'success')
      : result.outcome === 'approval_required'
        ? statusBadge('Held', 'warning')
        : result.outcome === 'blocked'
          ? statusBadge('Refused')
          : statusBadge('Cannot tell yet');
  return html`<div>
    ${badge} ${result.reason}
    ${result.workflow ? html`<small>${approvalRouteLabel(result.workflow.name)} · ${routeText(result.workflow)}</small>` : nothing}
    ${
      result.credential
        ? html`<small
            >${result.credential.preloop}
            ${
              result.credential.upstream?.mode
                ? (
                    {
                      none: '· No upstream sign-in needed',
                      shared: '· Shared sign-in',
                      owner: '· Agent owner’s sign-in',
                      member: '· Personal sign-in',
                      service: '· Service account',
                      pending_signin: '· Sign-in needed',
                    } as Record<string, string>
                  )[result.credential.upstream.mode]
                : ''
            }</small
          >`
        : nothing
    }
    ${result.if_signed_in ? html`<small>If you sign in · ${({ approval_required: 'Held', blocked: 'Refused', allowed: 'Allowed' } as Record<string, string>)[result.if_signed_in] || 'Cannot tell yet'} (unverified)</small>` : nothing}
  </div>`;
}
export function minorUnits(value: string): number {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim());
  if (!match) throw Error('Use pounds and up to two decimal places.');
  const amount = Number(match[1] + (match[2] || '').padEnd(2, '0'));
  if (!Number.isSafeInteger(amount + 1))
    throw Error('Choose a smaller amount.');
  return amount;
}
export function boundary(amount: number): Record<string, unknown>[] {
  return [
    ...[amount - 1, amount, amount + 1].map((value) => ({
      amount: value,
      currency: 'gbp',
    })),
    { amount: amount + 1, currency: 'eur' },
    { amount: amount + 1 },
  ];
}
export function refundExpression(amount: number): string {
  return `(args.currency == "gbp" || args.currency == "GBP") && args.amount > ${amount}`;
}
export const ruleStyles = [
  ...toolsStyles,
  css`
    :host {
      min-width: 0;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: var(--sl-spacing-medium);
    }
    .surface > h2:first-child {
      margin-top: 0;
    }
    .fields small,
    .line small {
      display: block;
    }
    label {
      display: grid;
      gap: var(--sl-spacing-x-small);
      font-weight: 500;
      min-width: 0;
    }
    input:not([type='checkbox']),
    select,
    textarea {
      color: inherit;
      background: var(--console-surface);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-medium);
      padding: var(--sl-spacing-x-small) var(--sl-spacing-small);
      box-sizing: border-box;
      font: inherit;
      width: 100%;
      min-width: 0;
      min-height: var(--target);
    }
    select {
      ${selectArrowStyles}
    }
    textarea {
      resize: vertical;
      min-height: 5rem;
    }
    .check {
      display: flex;
      align-items: center;
      font-weight: 400;
    }
    .danger {
      margin-inline-start: var(--sl-spacing-large);
    }
    a {
      overflow-wrap: anywhere;
    }
    p {
      line-height: 1.55;
      margin-block: var(--sl-spacing-x-small);
    }
    .sheet {
      display: grid;
      gap: var(--sl-spacing-medium);
      min-width: 0;
    }
    .sheet > *,
    .bar > * {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .steps {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    @media (max-width: 767px) {
      .grid {
        grid-template-columns: 1fr;
      }
      .danger {
        margin-inline-start: 0;
        margin-top: var(--sl-spacing-large);
      }
    }
    @media (prefers-reduced-motion: reduce) {
      sl-dialog {
        --sl-transition-fast: 0ms;
        --sl-transition-medium: 0ms;
      }
    }
  `,
];

/** Keep private samples in this instance only, away from the session read cache. */
@customElement('rule-matches')
export class RuleMatches extends LitElement {
  static styles = ruleStyles;
  @property({ attribute: false }) draft!: Draft;
  @property({ attribute: false }) review!: Review;
  @property({ attribute: false }) counts!: Counts;
  @state() private rows: Match[] = [];
  @state() private cursor: string | null = null;
  @state() private totals?: Counts;
  @state() private error = '';
  @state() private busy = false;
  @state() private status = '';
  @state() private query = '';
  private timer?: number;
  private active?: AbortController;
  protected willUpdate(changes: PropertyValues<this>): void {
    if (changes.has('review')) {
      clearTimeout(this.timer);
      this.query = '';
      this.active?.abort();
      this.rows = [...this.review.items];
      this.cursor = this.review.nextCursor;
      this.totals = this.counts;
      this.error = '';
      this.busy = false;
      this.status = '';
    }
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    clearTimeout(this.timer);
    this.active?.abort();
  }
  private async read(status: string, append = false): Promise<void> {
    this.active?.abort();
    const { signal } = (this.active = new AbortController());
    this.busy = true;
    this.error = '';
    this.status = status;
    clearTimeout(this.timer);
    const query = new URLSearchParams({ status, q: this.query });
    if (append && this.cursor) query.set('cursor', this.cursor);
    else {
      this.rows = [];
      this.totals = undefined;
      this.cursor = null;
    }
    try {
      const [page, counts] = await Promise.all([
        send<Review>('/review?' + query, this.draft, signal),
        append
          ? this.totals
          : send<Counts>('/review?count=true&' + query, this.draft, signal),
      ]);
      if (signal.aborted) return;
      if (
        page.revision !== this.review.revision ||
        counts?.revision !== page.revision
      )
        throw Error('Matches changed. Check the draft again.');
      this.rows = [...this.rows, ...page.items];
      this.cursor = page.nextCursor;
      this.totals = counts;
    } catch (e) {
      if (!signal.aborted) this.error = (e as Error).message;
    } finally {
      if (!signal.aborted) this.busy = false;
    }
  }
  render(): unknown {
    const totals = this.counts.totals;
    return html`<details>
      <summary>
        ${totals.Matched || 0} matched · ${totals.Excluded || 0} excluded ·
        ${totals.Unresolved || 0} unresolved
      </summary>
      <div class="bar">
        <sl-input
          size="small"
          clearable
          aria-label="Search matches"
          placeholder="Search matches"
          .value=${this.query}
          @sl-input=${(e: Event) => {
            this.query = (e.target as HTMLInputElement).value;
            clearTimeout(this.timer);
            this.timer = window.setTimeout(() => this.read(this.status), 200);
          }}
        ></sl-input
        >${['', 'Matched', 'Excluded', 'Unresolved'].map((s) => html`<sl-button size="small" ?disabled=${s === this.status} @click=${() => this.read(s)}>${s || 'All tools'}</sl-button>`)}
      </div>
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
      <console-windowed-list
        label="Matches"
        embedded
        .rows=${this.rows}
        .count=${this.totals}
        .more=${!!this.cursor}
        .fetching=${this.busy}
        .loading=${this.busy && !this.rows.length}
        .columns=${[{ label: 'Tool' }, { label: 'Match' }, { label: 'Reason' }]}
        .present=${(r: Match): ConsoleRow => ({
          id: r.id,
          name:
            r.source_name +
            ' · ' +
            toolLabel({ name: r.name, source: r.id.split('/')[0] }),
          href: '/console/tools',
          facts: [r.match, r.reason],
          actions:
            r.match === 'Matched'
              ? html`<button
                    @click=${() => this.dispatchEvent(new CustomEvent('sample', { detail: r.id }))}
                  >
                    Test this tool
                  </button>
                  <button
                    @click=${() => this.dispatchEvent(new CustomEvent('exclude', { detail: r.id }))}
                  >
                    Exclude
                  </button>`
              : nothing,
        })}
        @load-more=${() => this.read(this.status, true)}
      ></console-windowed-list>
    </details>`;
  }
}

/** A bounded, searchable selector sharing the collection's authorized pages. */
@customElement('rule-picker')
export class RulePicker extends LitElement {
  static styles = ruleStyles;
  @property({ attribute: false }) session!: ConsoleSession;
  @property() kind = 'tools';
  @property() label = 'Tool';
  @property() selected = '';
  @property() selectedName = '';
  @property({ type: Boolean }) byName = false;
  @property() placeholder = 'Choose a tool';
  @property() source = '';
  @property() omit = '';
  /** Start with the account's default row, or with the only one there is. */
  @property({ type: Boolean }) suggest = false;
  private offered = false;
  @state() private offset = 0;

  @state() private query = '';
  private list?: Directory<Tool & Destination>;
  private timer?: number;
  /** Choose the tool with this id, or the one with exactly this name. */
  fillFromAgent(value: string, id?: string): boolean {
    // The page can open with it chosen. Choosing again would drop a condition.
    if (id && this.selected === id) return true;
    const p = this.list?.pager;
    if (!p?.ready || p.loading) return false;
    const found = p.rows.filter(
      (row) =>
        !row.unavailable &&
        row.ready !== false &&
        (id ? row.id === id : row.id === value || row.name === value)
    );
    if (found.length === 1) {
      this.dispatchEvent(new CustomEvent('choose', { detail: found[0] }));
      return true;
    }
    if (!found.length && p.hasMore && !this.query) {
      this.query = value;
      this.load();
    }
    return false;
  }

  private load(): void {
    this.list?.pager.disconnect();
    this.offset = 0;
    this.offered = false;
    if (this.session?.enabled)
      this.list = new Directory(this, this.session, directory, {
        kind: this.kind,
        source: this.source,
        q: this.query,
      });
  }
  protected willUpdate(changes: PropertyValues<this>): void {
    if (changes.has('kind') || changes.has('session') || changes.has('source'))
      this.load();
  }
  protected updated(): void {
    const p = this.list?.pager;
    if (!this.suggest || this.offered || !p?.ready || p.loading) return;
    this.offered = true;
    const row =
      p.rows.find((item) => item.default) ??
      (p.hasMore || p.rows.length > 1 ? undefined : p.rows[0]);
    if (
      this.selected ||
      this.query ||
      p.pageFailed ||
      !row ||
      row.unavailable ||
      row.ready === false
    )
      return;
    this.dispatchEvent(new CustomEvent('choose', { detail: row }));
  }
  disconnectedCallback(): void {
    super.disconnectedCallback();
    clearTimeout(this.timer);
    this.list?.pager.disconnect();
  }
  render(): unknown {
    const p = this.list?.pager;
    const rows = p?.rows
      .slice(this.offset, this.offset + 50)
      .filter((r) => r.id !== this.omit);
    const keyOf = (row: Tool): string => (this.byName ? row.name : row.id);
    const label = (name: string) =>
      this.kind === 'workflows' ? approvalRouteLabel(name) : name;
    const selected = rows?.find((r) => keyOf(r) === this.selected);
    return html`<div>
      <label
        >${this.label}
        <select
          .value=${this.selected}
          @change=${(e: Event) => {
            const key = (e.target as HTMLSelectElement).value;
            const choice = p?.rows.find((r) => keyOf(r) === key);
            if (!key || choice)
              this.dispatchEvent(new CustomEvent('choose', { detail: choice }));
          }}
        >
          <option value="" ?selected=${!this.selected}>
            ${this.placeholder}
          </option>
          ${this.selected && !selected ? html`<option selected value=${this.selected}>${label((this.byName ? this.selected : this.selectedName) || 'Current selection')}</option>` : nothing}
          ${rows?.map((r) => html`<option value=${keyOf(r)} ?selected=${this.selected === keyOf(r)} ?disabled=${r.unavailable || r.ready === false}>${this.kind === 'tools' ? r.source_name + ' · ' : ''}${this.kind === 'tools' ? toolLabel(r) : label(r.name)}${r.ready === false ? ' · Needs setup' : ''}</option>`)}
        </select></label
      >
      ${p?.pageFailed ? html`<p role="alert">Could not load choices. <button @click=${() => p.retry()}>Retry</button></p>` : nothing}
      ${
        p?.hasMore || this.query || (p && p.rows.length > 50)
          ? html`<div class="bar">
              <sl-input
                size="small"
                placeholder=${'Search ' + this.kind}
                aria-label=${'Search ' + this.kind}
                .value=${this.query}
                @sl-input=${(e: Event) => {
                  this.query = (e.target as HTMLInputElement).value;
                  clearTimeout(this.timer);
                  this.timer = window.setTimeout(() => this.load(), 200);
                }}
              ></sl-input>
              ${this.offset > 0 ? html`<sl-button size="small" @click=${() => (this.offset -= 50)}>Previous</sl-button>` : nothing}
              ${
                p && (p.hasMore || p.rows.length > this.offset + 50)
                  ? html`<sl-button
                      size="small"
                      ?disabled=${p.loading}
                      @click=${async () => {
                        if (p.rows.length <= this.offset + 50)
                          await p.loadMore();
                        if (
                          this.list?.pager === p &&
                          p.rows.length > this.offset + 50
                        )
                          this.offset += 50;
                      }}
                      >Next 50</sl-button
                    >`
                  : nothing
              }
            </div>`
          : nothing
      }
      ${this.kind === 'workflows' && this.selected ? html`<small>${selected ? routeText(selected) : p?.loading ? 'Checking routing…' : 'Review the selected route.'}</small>` : nothing}
    </div>`;
  }
}
