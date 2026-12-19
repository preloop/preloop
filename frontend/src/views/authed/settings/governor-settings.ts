import '../../../components/console-route-skeleton';
import { LitElement, css, html, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { keyed } from 'lit/directives/keyed.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { type ConsoleSession } from '../../../console-session';
import { ConsolePager, type ConsoleCount } from '../../../console-paging';
import type { ListAnchor } from '../../../components/console-windowed-list';
import { readStatus, type ConsoleReadCache } from '../../../console-read-cache';
import { pressConsoleLink } from '../../../console-transition';
import {
  INBOX_CHANGED_EVENT,
  refreshInboxCount,
} from '../../../console-inbox-item';
import { hasPermission } from '../../../permissions';
import { pageTitle } from '../../../utils/page-title';
import {
  GovernorRevisionConflictError,
  updateFlowGovernor,
} from '../../../flow-governor-api';
import {
  GOVERNOR_RULE_TYPE_LABELS,
  GOVERNOR_RULE_TYPES,
  MAX_GOVERNOR_RULES,
  governorDraftError,
  governorDraftOf,
  governorHeldLine,
  type GovernorPolicy,
  type GovernorRule,
  type GovernorActiveHold,
  type GovernorFlowEvaluation,
} from '../../../utils/flow-governor';
import { parseNameList } from '../../../utils/flow-precheck';
import { statusBadge } from '../../../utils/status-badge';
import { formatRelativeTime } from '../../../utils/date';
import consoleStyles from '../../../styles/console-styles.css?inline';
import {
  decisionStyles,
  decisionVisit,
  type FlowDecisionList,
  governorKey,
  readDecision,
  readSettings,
  retries,
} from '../flow-decisions';
import { decisionRoute } from '../flows-route';

interface Participant
  extends
    GovernorActiveHold,
    Partial<
      Pick<GovernorFlowEvaluation, 'action' | 'summary' | 'error_message'>
    > {
  id: string;
  execution_id?: string;
  inbox_id?: string;
}
interface Page {
  flows: Participant[];
  next_after: string | null;
}
type Count = ConsoleCount & { held: number };
const livePosition = new WeakMap<
  ConsoleReadCache,
  {
    visit: string;
    q: string;
    held: boolean;
    selected: string;
    anchor?: ListAnchor;
  }
>();
const path = '/flow-governor';
const resources = [
  'governed',
  'governed.count',
  'governor.check',
  'governor.check.count',
];
function sameSettings(a: GovernorPolicy, b: GovernorPolicy): boolean {
  // PostgreSQL can reorder JSON object keys. Rule order remains significant.
  const canonical = (policy: GovernorPolicy) =>
    JSON.stringify(governorDraftOf(policy), (_, value: unknown) =>
      value && typeof value === 'object' && !Array.isArray(value)
        ? Object.fromEntries(
            Object.entries(value).sort(([x], [y]) => x.localeCompare(y))
          )
        : value
    );
  return canonical(a) === canonical(b);
}
const ruleName = (type: string) =>
  type === 'default_branch_ci'
    ? 'Default branch checks'
    : (GOVERNOR_RULE_TYPE_LABELS[
        type as keyof typeof GOVERNOR_RULE_TYPE_LABELS
      ] ?? type);
function newRule(type: string, id = ''): GovernorRule {
  if (type === 'default_branch_ci')
    return { id, type, state: 'failing', required_only: true };
  if (type === 'open_pull_requests')
    return {
      id,
      type,
      min_count: 1,
      authors: { include: [], exclude: [] },
      include_drafts: false,
    };
  return {
    id,
    type,
    max_queued: null,
    max_oldest_minutes: null,
    workflows: [],
  };
}

@customElement('governor-settings')
export class GovernorSettings extends LitElement {
  @property({ attribute: false }) session!: ConsoleSession;
  private visit = '';
  @state() private saved?: GovernorPolicy;
  @state() private draft?: GovernorPolicy;
  @state() private newer?: GovernorPolicy;
  @state() private message = '';
  @state() private problem = '';
  @state() private conflict = false;
  @state() private saving = false;
  @state() private denied = false;
  @state() private stale = '';
  @state() private q = '';
  @state() private held = false;
  @state() private selected = '';
  @state() private checking = false;
  @state() private reviewed = false;
  private pager?: ConsolePager<Participant>;
  private stop?: () => void;
  private read?: AbortController;
  private timer?: number;
  private get edit(): boolean {
    return (
      hasPermission(this.session.permissions, 'edit_flows') && !this.denied
    );
  }
  private get run(): boolean {
    return (
      hasPermission(this.session.permissions, 'execute_flows') && !this.denied
    );
  }
  private get dirty(): boolean {
    return (
      !!this.saved && !!this.draft && !sameSettings(this.saved, this.draft)
    );
  }
  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle('Flow settings');
    this.stop = this.session.cache.onDispose(() => this.revoke());
    if (this.denied || !hasPermission(this.session.permissions, 'view_flows')) {
      this.revoke();
      return;
    }
    const id = new URLSearchParams(location.search).get('flow_id');
    if (id && /^[a-f0-9-]{36}$/i.test(id)) this.selected = id;
    this.visit = decisionVisit();
    const saved = livePosition.get(this.session.cache);
    const last = saved?.visit === this.visit ? saved : undefined;
    if (last) {
      this.q = last.q;
      this.held = last.held;
      this.selected = last.selected;
    }
    void this.load();
    this.participants(false, last?.anchor);
  }
  disconnectedCallback(): void {
    if (!this.denied && !this.checking)
      livePosition.set(this.session.cache, {
        visit: this.visit,
        q: this.q,
        held: this.held,
        selected: this.selected,
        anchor: this.renderRoot
          .querySelector<FlowDecisionList>('flow-decision-list')
          ?.anchor(),
      });
    this.stop?.();
    this.cancel();
    super.disconnectedCallback();
  }
  private cancel(): void {
    clearTimeout(this.timer);
    this.read?.abort();
    this.pager?.disconnect();
    this.pager = undefined;
  }
  private revoke(): void {
    this.cancel();
    this.saved = this.draft = this.newer = undefined;
    livePosition.delete(this.session.cache);
    this.denied = true;
    this.q = this.message = this.problem = this.selected = '';
  }
  private invalidateReview(newer?: GovernorPolicy): void {
    if (this.conflict && newer) {
      this.newer = newer;
      return;
    }
    this.conflict = true;
    this.newer = newer;
    this.reviewed = false;
    this.message = '';
    this.session.cache.invalidate(...resources);
    this.participants();
  }
  private async load(compare = false): Promise<void> {
    if (this.denied) return;
    this.read?.abort();
    const controller = (this.read = new AbortController());
    const { hit, refresh } = this.session.cache.read(
      governorKey,
      readSettings,
      controller.signal
    );
    this.stale = '';
    if (hit && !this.draft) this.saved = this.draft = hit.value;
    try {
      const fresh = await refresh;
      if (controller.signal.aborted) return;
      if (compare || (this.dirty && this.saved?.revision !== fresh.revision)) {
        this.invalidateReview(fresh);
      } else if (!this.dirty) {
        this.saved = this.draft = fresh;
      }
    } catch {
      if (!controller.signal.aborted)
        this.stale =
          'Could not load flow settings.' +
          (hit
            ? ' Showing data from ' +
              formatRelativeTime(new Date(hit.savedAt).toISOString()) +
              '.'
            : '');
    }
  }
  private participants(check = false, anchor?: ListAnchor): void {
    clearTimeout(this.timer);
    this.pager?.disconnect();
    if (this.denied || this.session.cache.disposed) return;
    const cache = this.session.cache;
    this.checking = check;
    const draft = this.draft;
    const q = this.q;
    const filters = { q, held: this.held, flow_id: this.selected };
    const query = new URLSearchParams({
      q,
      held: String(this.held),
      execute: String(check),
    });
    if (this.selected) query.set('flow_id', this.selected);
    const pager: ConsolePager<Participant> = new ConsolePager<Participant>(
      cache,
      { resource: check ? 'governor.check' : 'governed', filters },
      {
        count: (signal) =>
          readDecision<Count>(path + '/flows/count?' + query, signal),
        page: async (after, limit, signal) => {
          const params = new URLSearchParams(query);
          params.delete('execute');
          if (after) params.set('after', after);
          params.set('limit', String(limit));
          let page: Page;
          try {
            page =
              check && draft
                ? await readDecision<Page>(path + '/evaluate', signal, {
                    policy: governorDraftOf(draft),
                    revision: draft.revision,
                    q,
                    after,
                    limit,
                  })
                : await readDecision<Page>(path + '/flows?' + params, signal);
          } catch (error) {
            if (!signal.aborted && readStatus(error) === 412) {
              this.invalidateReview();
              void this.load(true);
            }
            throw error;
          }
          return {
            items: page.flows.map((flow) => ({ ...flow, id: flow.flow_id })),
            nextCursor: page.next_after,
          };
        },
      },
      () => {
        if (
          check &&
          pager === this.pager &&
          draft === this.draft &&
          !this.conflict
        )
          this.reviewed =
            pager.ready &&
            !pager.loading &&
            !pager.pageFailed &&
            !!pager.count &&
            !pager.countFailed;
        this.requestUpdate();
      }
    );
    this.pager = pager;
    void pager.refresh(!!anchor);
    if (anchor)
      void this.updateComplete.then(() =>
        this.renderRoot
          .querySelector<FlowDecisionList>('flow-decision-list')
          ?.restore(anchor)
      );
  }
  private change(patch: Partial<GovernorPolicy>): void {
    if (!this.draft || !this.edit || this.saving) return;
    this.draft = { ...this.draft, ...patch };
    this.message = this.problem = '';
    this.reviewed = false;
    if (this.checking) this.participants();
  }
  private resetChecks(): void {
    this.session.cache.invalidate('governor.check', 'governor.check.count');
    this.selected = this.q = '';
    this.held = false;
  }
  private validate(): boolean {
    if (!this.draft) return false;
    const draft = governorDraftOf(this.draft);
    draft.rules = draft.rules.map((rule) =>
      rule.type === 'open_pull_requests' ? { min_count: 1, ...rule } : rule
    );
    const invalid = draft.rules.some(
      (r) => Number(r.max_queued) > 100 || Number(r.max_oldest_minutes) > 10080
    );
    const ids = draft.rules.map((r) => r.id);
    this.problem =
      new Set(ids).size < ids.length
        ? 'Use a unique rule name.'
        : invalid
          ? 'Use at most 100 queued runs or 10,080 minutes.'
          : Number(draft.escalate_after_hours) > 8760
            ? 'Use at most 8,760 hours.'
            : (governorDraftError(draft) ?? '');
    return !this.problem;
  }
  private check(): void {
    if (this.saving || !this.run || this.conflict || !this.validate()) return;
    this.resetChecks();
    this.message = this.dirty ? 'Review the check results before saving.' : '';
    this.reviewed = false;
    this.participants(true);
    void this.updateComplete.then(() =>
      this.renderRoot.querySelector<HTMLElement>('aside h2')?.focus()
    );
  }
  private async save(): Promise<void> {
    if (
      !this.edit ||
      !this.draft ||
      !this.dirty ||
      this.saving ||
      this.conflict ||
      !this.validate()
    )
      return;
    if (this.run && !this.reviewed) {
      this.check();
      return;
    }
    if (
      !this.run &&
      this.reviewed &&
      (!this.pager?.ready ||
        this.pager.pageFailed ||
        !this.pager.count ||
        this.pager.countFailed)
    ) {
      this.problem = 'Review the participating flows after they load.';
      return;
    }
    if (!this.run && !this.reviewed) {
      this.resetChecks();
      this.participants();
      this.reviewed = true;
      this.message =
        'Review the participating flows and current holds. Checking the draft requires run access. Choose Save changes again to confirm.';
      return;
    }
    const draft = this.draft;
    this.saving = true;
    this.message = '';
    const cache = this.session.cache;
    let wrote = false;
    try {
      await updateFlowGovernor(governorDraftOf(draft), {
        revision: draft.revision,
        summary: true,
      });
      wrote = true;
    } catch (error) {
      if (cache.disposed || !this.isConnected) return;
      if ([401, 403].includes(readStatus(error) ?? 0)) {
        cache.dispose();
        return;
      }
      if (error instanceof GovernorRevisionConflictError) {
        this.invalidateReview();
        this.saving = false;
        await this.load(true);
        return;
      }
      if ((readStatus(error) ?? 500) < 500) {
        this.problem = (error as Error).message;
        this.saving = false;
        return;
      }
    }
    cache.invalidate(
      governorKey.resource,
      ...resources,
      'console.inbox',
      'console.inbox.count',
      'home'
    );
    if (cache.disposed || !this.isConnected) return;
    try {
      const actual = await cache.read(governorKey, readSettings).refresh;
      if (this.denied || !this.isConnected) return;
      if (
        actual.revision === draft.revision + 1 &&
        sameSettings(actual, draft)
      ) {
        this.saved = this.draft = actual;
        this.reviewed = false;
        this.message =
          (wrote ? 'Saved.' : 'Settings confirmed.') +
          ' Revision ' +
          actual.revision +
          '. No live check confirmed yet.';
        this.participants();
        window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
        void refreshInboxCount();
      } else if (actual.revision !== draft.revision) {
        this.invalidateReview(actual);
      } else this.problem = 'No change recorded. Your draft is still here.';
    } catch {
      this.problem =
        'Save unconfirmed. Read the current settings before retrying.';
      if (!this.denied && this.isConnected) this.invalidateReview();
    } finally {
      this.saving = false;
    }
  }
  private updateRule(index: number, rule: GovernorRule): void {
    this.change({
      rules: this.draft!.rules.map((r, i) => (i === index ? rule : r)),
    });
  }
  private number(
    label: string,
    key: string,
    value: unknown,
    set: (value: number | null) => void,
    max: number,
    hint = ''
  ): unknown {
    return html`<label
      >${label}<input
        type="number"
        step="1"
        min="1"
        max=${max}
        data-field=${key}
        .value=${value == null ? '' : String(value)}
        @input=${(e: Event) => {
          const input = e.target as HTMLInputElement;
          set(
            input.validity.badInput
              ? NaN
              : input.value === ''
                ? null
                : input.valueAsNumber
          );
        }}
      />
      ${hint ? html`<small>${hint}</small>` : nothing}</label
    >`;
  }
  private listInput(
    label: string,
    value: string[],
    set: (items: string[]) => void,
    hint: string
  ): unknown {
    return html`<label
      >${label}<input
        .value=${value.join(', ')}
        @input=${() => {
          this.reviewed = false;
          if (this.checking) this.participants();
        }}
        @change=${(e: Event) => set(parseNameList((e.target as HTMLInputElement).value))}
      /><small>${hint}</small></label
    >`;
  }
  private fields(rule: GovernorRule, i: number): unknown {
    const set = (key: string, value: unknown) =>
      this.updateRule(i, { ...rule, [key]: value });
    const check = (key: string, label: string, checked: boolean) =>
      html`<label class="check"
        ><input
          type="checkbox"
          .checked=${checked}
          @change=${(e: Event) => set(key, (e.target as HTMLInputElement).checked)}
        />${label}</label
      >`;
    if (rule.type === 'default_branch_ci')
      return html`<div class="grid">
          <label
            >Hold when checks are<select
              @change=${(e: Event) => set('state', (e.target as HTMLSelectElement).value)}
            >
              <option value="failing" ?selected=${rule.state !== 'passing'}>
                Failing
              </option>
              <option value="passing" ?selected=${rule.state === 'passing'}>
                Passing
              </option>
            </select></label
          >
          ${check('required_only', 'Only required checks', rule.required_only !== false)}
        </div>
        ${rule.branch ? html`<small>Checks branch ${rule.branch}.</small>` : nothing}`;
    if (rule.type === 'open_pull_requests') {
      const authors = rule.authors as
        { include?: string[]; exclude?: string[] } | undefined;
      return html`<div class="grid">
        ${this.listInput('Authors', authors?.include ?? [], (v) => set('authors', { ...authors, include: v }), 'Comma-separated logins. Blank includes all authors.')}
        ${this.listInput('Leave out authors', authors?.exclude ?? [], (v) => set('authors', { ...authors, exclude: v }), 'Comma-separated logins.')}
        ${this.number('Open pull requests', 'min_count', rule.min_count ?? (rule.min_count === null ? null : 1), (v) => set('min_count', v), 50, 'Hold at 1 to 50.')}
        ${check('include_drafts', 'Count drafts', !!rule.include_drafts)}
      </div>`;
    }
    if (rule.type === 'ci_queue')
      return html`<div class="grid">
          ${this.number('Queued runs', 'max_queued', rule.max_queued, (v) => set('max_queued', v), 100, 'Blank means no count limit.')}
          ${this.number('Oldest wait in minutes', 'max_oldest_minutes', rule.max_oldest_minutes, (v) => set('max_oldest_minutes', v), 10080, 'Blank means no wait limit.')}
        </div>
        ${this.listInput('Workflows', (rule.workflows as string[]) ?? [], (v) => set('workflows', v), 'Comma-separated names. Blank includes all workflows.')}`;
    return html`<small>This condition is kept as saved.</small>`;
  }
  private rule(rule: GovernorRule, index: number): unknown {
    return html`<section class="stack rule">
      <div class="line">
        <strong>Condition ${index + 1}</strong>
        ${
          this.edit
            ? html`<button
                aria-label=${'Remove condition ' + (rule.id || index + 1)}
                @click=${() => {
                  this.change({
                    rules: this.draft!.rules.filter((_, i) => i !== index),
                  });
                  void this.updateComplete.then(() =>
                    this.renderRoot
                      .querySelector<HTMLButtonElement>('[data-add]')
                      ?.focus()
                  );
                }}
              >
                <sl-icon name="trash"></sl-icon>Remove
              </button>`
            : nothing
        }
      </div>
      <label
        >Rule name<input
          data-field="id"
          maxlength="40"
          .value=${rule.id}
          @input=${(e: Event) => this.updateRule(index, { ...rule, id: (e.target as HTMLInputElement).value })}
        />
        <small>Use lowercase letters, digits, hyphens or underscores.</small>
      </label>
      <label
        >Hold when<select
          data-field="type"
          @change=${(e: Event) => this.updateRule(index, newRule((e.target as HTMLSelectElement).value, rule.id))}
        >
          ${GOVERNOR_RULE_TYPES.map((type) => html`<option value=${type} ?selected=${rule.type === type}>${ruleName(type)}</option>`)}
        </select></label
      >
      ${this.fields(rule, index)}
    </section>`;
  }
  private participant(row: Participant): unknown {
    const hold = row.held_since;
    const inbox = row.inbox_id;
    return html`<div class="participant">
      <div class="line">
        <a
          href=${'/console/flows/' + row.flow_id}
          @pointerdown=${pressConsoleLink}
          ><sl-icon name="diagram-2"></sl-icon
          >${row.flow_name || 'Unnamed flow'}</a
        >
        ${row.action ? (row.action === 'error' ? statusBadge('Cannot tell yet') : row.action === 'held' ? statusBadge('Would wait', 'warning') : statusBadge('Would pass', 'success')) : hold ? statusBadge('Waiting') : html`<sl-icon name="chevron-right"></sl-icon>`}
      </div>
      ${
        hold
          ? html`<small
                >${governorHeldLine({ governor: row.governor, since: hold })}
                ${row.governor?.policy_revision ? '· Revision ' + row.governor.policy_revision : ''}</small
              >
              <div class="actions">
                <a href=${'/console/runs/' + row.execution_id}>Open case</a>
                ${inbox ? html`<a href=${'/console/inbox?kind=limits&q=' + encodeURIComponent(inbox) + '&item=' + encodeURIComponent(inbox)}>Open in Inbox</a>` : nothing}
              </div>`
          : nothing
      }
      ${
        row.action && row.action !== 'pass'
          ? html`<small
                >${row.error_message || row.summary || row.held_by}</small
              >
              ${row.action === 'error' && hasPermission(this.session.permissions, 'view_trackers') ? html`<a href="/console/flows/trackers">Check tracker connection</a>` : nothing}`
          : nothing
      }
    </div>`;
  }
  private side(): unknown {
    const pager = this.pager;
    const counts = pager?.count as Count | undefined;
    return html`<aside class="surface stack">
      <h2 tabindex="-1">
        ${this.checking ? 'Check results' : 'Participating flows'}
      </h2>
      <div class="meta totals" data-skeleton-count role="status">
        ${counts ? html`${counts.matched} of ${counts.total} flows · ${counts.held} waiting now` : html`<span class="placeholder short"></span>`}
      </div>
      ${
        this.checking
          ? html`<small
                >${pager?.pageFailed || pager?.countFailed ? 'Check incomplete.' : this.reviewed ? 'Draft checked.' : 'Checking draft…'}
                Nothing was
                recorded.${pager?.hasMore ? ' Load more to check the next flows.' : ''}</small
              >
              <button @click=${() => this.participants()}>
                Show live holds
              </button>`
          : html` ${
              this.selected
                ? html`<button
                    @click=${() => {
                      this.selected = '';
                      this.participants();
                    }}
                  >
                    Show all flows
                  </button>`
                : html` <input
                      aria-label="Filter participating flows"
                      maxlength="200"
                      type="search"
                      placeholder="Find a flow"
                      .value=${this.q}
                      @input=${(e: Event) => {
                        this.q = (e.target as HTMLInputElement).value;
                        clearTimeout(this.timer);
                        this.pager?.disconnect();
                        this.pager = undefined;
                        this.timer = window.setTimeout(
                          () => this.participants(),
                          220
                        );
                      }}
                    />
                    <label class="check"
                      ><input
                        type="checkbox"
                        .checked=${this.held}
                        @change=${() => {
                          this.held = !this.held;
                          this.participants();
                        }}
                      />Waiting now</label
                    >`
            }`
      }
      ${pager ? retries(pager, this.checking ? 'Checks' : 'Flows') : nothing}
      ${
        pager?.ready && !pager.rows.length
          ? html`<p class="meta">
              ${this.q || this.held || this.selected ? 'No matching flows.' : 'No participating flows in your scope.'}
            </p>`
          : pager?.pageFailed && !pager.ready
            ? nothing
            : keyed(
                pager,
                html`<flow-decision-list
                  embedded
                  label="Participating flows"
                  .rows=${pager?.rows ?? []}
                  .loading=${!pager?.ready}
                  .count=${counts}
                  .present=${(row: Participant) => ({ id: row.id, content: this.participant(row) })}
                  .more=${pager?.hasMore && !pager?.pageFailed}
                  .fetching=${pager?.loading}
                  @load-more=${() => pager?.loadMore()}
                ></flow-decision-list>`
              )
      }
    </aside>`;
  }
  private compare(): unknown {
    const newer = this.newer;
    return html`<section class="stack" role="alert">
      <strong>Review the newer settings first.</strong>
      ${
        newer
          ? html`<p>
                Revision ${newer.revision} ·
                ${newer.enabled ? 'Enabled' : 'Off'} ·
                ${newer.escalate_after_hours ? 'Inbox after ' + newer.escalate_after_hours + ' hours' : 'No escalation'}
              </p>
              ${newer.rules.map(
                (rule) =>
                  html`<div>
                    ${rule.id} · ${ruleName(rule.type)}
                    <div class="meta">
                      ${
                        rule.type === 'ci_queue'
                          ? [
                              rule.max_queued
                                ? rule.max_queued + ' queued'
                                : '',
                              rule.max_oldest_minutes
                                ? rule.max_oldest_minutes + ' minutes'
                                : '',
                              (rule.workflows as string[] | undefined)?.join(
                                ', '
                              ),
                            ]
                              .filter(Boolean)
                              .join(' · ')
                          : rule.type === 'open_pull_requests'
                            ? [
                                String(rule.min_count ?? 1) + ' open',
                                rule.include_drafts
                                  ? 'Includes drafts'
                                  : 'Excludes drafts',
                                ...Object.entries(
                                  (rule.authors ?? {}) as Record<
                                    string,
                                    string[]
                                  >
                                )
                                  .filter(([, v]) => v.length)
                                  .map(([k, v]) => k + ' ' + v.join(', ')),
                              ].join(' · ')
                            : [
                                rule.state ?? 'failing',
                                rule.required_only === false
                                  ? 'All checks'
                                  : 'Required checks',
                                rule.branch,
                              ]
                                .filter(Boolean)
                                .join(' · ')
                      }
                    </div>
                    <details>
                      <summary>All fields</summary>
                      <pre>${JSON.stringify(rule, null, 2)}</pre>
                    </details>
                  </div>`
              )}
              <div class="actions">
                <button @click=${() => this.acceptVersion(true)}>
                  Keep my draft for review
                </button>
                <button @click=${() => this.acceptVersion(false)}>
                  Discard my draft
                </button>
              </div>`
          : html`<button @click=${() => this.load(true)}>
              Read current settings
            </button>`
      }
    </section>`;
  }
  private acceptVersion(keep: boolean): void {
    this.saved = this.newer!;
    this.draft = keep
      ? { ...this.draft!, revision: this.saved.revision }
      : this.saved;
    this.newer = undefined;
    this.conflict = this.reviewed = false;
    this.message = this.problem = '';
    this.resetChecks();
    this.participants();
  }
  render(): unknown {
    const draft = this.draft;
    const disabled = !this.edit || this.saving;
    return html`<a
        class="crumb"
        href="/console/flows"
        @pointerdown=${pressConsoleLink}
        >Flows <sl-icon name="chevron-right"></sl-icon>
        <span class="meta">Flow settings</span></a
      >
      <console-route-skeleton
        .shape=${{ ...decisionRoute(false, this.session.permissions), filters: undefined }}
        .busy=${false}
      >
        ${this.edit ? html`<button slot="actions" class="primary" data-save ?disabled=${!this.dirty || this.saving || this.conflict || (this.checking && !this.reviewed)} @click=${this.save}>${this.saving ? 'Saving…' : 'Save changes'}</button>` : nothing}
        ${
          this.denied
            ? html`<p role="alert">
                Flow settings are outside your access. Ask an admin for access.
              </p>`
            : html` ${this.stale ? html`<p role="alert">${this.stale} <button @click=${() => this.load(this.conflict)}>Retry</button></p>` : nothing}
                <div class="layout">
                  <div class="surface stack" aria-busy=${!draft && !this.stale}>
                    <div class="line">
                      <h2>Flow governor</h2>
                      ${draft ? html`<span class="meta">Revision ${draft.revision} ${this.dirty ? '· Draft' : ''}</span>` : nothing}
                    </div>
                    ${this.conflict ? this.compare() : nothing}
                    ${this.message ? html`<p role="status">${this.message}</p>` : nothing}
                    ${this.problem ? html`<p role="alert">${this.problem}</p>` : nothing}
                    ${
                      draft
                        ? html`
                            ${!this.edit ? html`<small>You can read settings without editing.</small>` : nothing}
                            <fieldset ?disabled=${disabled} class="stack">
                              <label class="check"
                                ><input
                                  type="checkbox"
                                  data-field="enabled"
                                  .checked=${draft.enabled}
                                  @change=${(e: Event) => this.change({ enabled: (e.target as HTMLInputElement).checked })}
                                />Hold flows when a condition matches</label
                              >
                              ${draft.rules.length ? draft.rules.map((rule, i) => this.rule(rule, i)) : html`<p>Hold participating flows when a condition matches.</p>`}
                              ${
                                this.edit
                                  ? html`<button
                                      data-add
                                      ?disabled=${draft.rules.length >= MAX_GOVERNOR_RULES}
                                      @click=${() => {
                                        this.change({
                                          rules: [
                                            ...draft.rules,
                                            newRule('default_branch_ci'),
                                          ],
                                        });
                                        void this.updateComplete.then(() =>
                                          Array.from(
                                            this.renderRoot.querySelectorAll<HTMLInputElement>(
                                              '[data-field=id]'
                                            )
                                          )
                                            .pop()
                                            ?.focus()
                                        );
                                      }}
                                    >
                                      <sl-icon name="plus-lg"></sl-icon>Add
                                      condition
                                    </button>`
                                  : nothing
                              }
                              ${this.number('Show in Inbox after (hours)', 'escalate_after_hours', draft.escalate_after_hours, (v) => this.change({ escalate_after_hours: v }), 8760, 'Leave blank for no escalation.')}
                            </fieldset>
                            ${
                              this.dirty && this.edit && !this.conflict
                                ? html`<button
                                    ?disabled=${this.saving}
                                    @click=${() => {
                                      this.draft = this.saved;
                                      this.reviewed = false;
                                      this.message = this.problem = '';
                                      this.resetChecks();
                                      this.participants();
                                      void this.updateComplete.then(() =>
                                        this.renderRoot
                                          .querySelector<HTMLInputElement>(
                                            '[data-field=enabled]'
                                          )
                                          ?.focus()
                                      );
                                    }}
                                  >
                                    Discard changes
                                  </button>`
                                : nothing
                            }
                            <p class="meta">
                              Matching flows will wait on their next check.
                              Running jobs continue.
                            </p>
                            ${this.run ? html`<button data-check ?disabled=${this.saving || this.conflict || (this.pager?.loading && this.checking)} @click=${this.check}>Check now</button>` : html`<small>Check now requires run access.</small>`}
                          `
                        : this.stale
                          ? nothing
                          : html`<span class="placeholder short"></span
                              >${[1, 2, 3, 4].map(() => html`<span class="placeholder" data-skeleton-row></span>`)}`
                    }
                  </div>
                  ${this.side()}
                </div>`
        }
      </console-route-skeleton>`;
  }
  static styles = [
    unsafeCSS(consoleStyles),
    decisionStyles,
    css`
      .totals {
        min-height: 1.25rem;
      }
      .totals .placeholder {
        height: 1rem;
      }
      pre {
        white-space: pre-wrap;
        overflow-wrap: anywhere;
      }
      .layout {
        display: grid;
        grid-template-columns: minmax(0, 1fr) minmax(19rem, 30%);
        gap: var(--sl-spacing-medium);
        align-items: start;
      }
      .crumb {
        font-size: var(--console-text-meta);
        margin-bottom: var(--sl-spacing-x-small);
      }
      fieldset {
        margin: 0;
        padding: 0;
        border: 0;
        min-inline-size: 0;
      }
      .grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
        align-items: end;
        gap: var(--sl-spacing-medium);
      }
      .rule {
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-small);
      }
      aside {
        --console-list-height: 50dvh;
      }
      pre {
        white-space: pre-wrap;
        font-size: var(--console-text-meta);
      }
      @media (max-width: 940px) {
        pre {
          white-space: pre-wrap;
          overflow-wrap: anywhere;
        }
        .layout {
          grid-template-columns: minmax(0, 1fr);
        }
      }
    `,
  ];
}
