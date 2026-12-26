/**
 * One way to change many runs, flows or runners at once.
 *
 * `WorkSelection` holds what a person picked: explicit rows, a whole group or
 * every matching row, with exclusions, and the filters it was picked under.
 * `renderSelectionBar` draws the bar above a grouped list. The
 * `work-selection-dialog` element walks the three steps: choose the scope,
 * review the exact frozen list the server will change, then read a receipt
 * per row (failures first) and retry only those.
 */
import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import { readStatus } from '../console-read-cache';
import { statusBadge, type StatusTone } from '../utils/status-badge';
import type SlDialog from '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  applySelection,
  previewSelection,
  selectionItems,
  selectionProgress,
  SelectionExpiredError,
  type WorkAction,
  type WorkItem,
  type WorkItemOutcome,
  type WorkKind,
  type WorkPreview,
  type WorkProgress,
  type WorkSelectionRequest,
} from '../run-groups-api';
import consoleStyles from '../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../styles/reduced-motion';

export interface SelectionGroup {
  by: string;
  key: string;
  label: string;
  count: number;
}

export type SelectionMode = 'ids' | 'group' | 'all';

/** What a person picked on a grouped page, across pages and groups. */
export class WorkSelection {
  mode: SelectionMode = 'ids';
  readonly ids = new Map<string, string>();
  readonly excluded = new Map<string, string>();
  group?: SelectionGroup;
  matched = 0;
  filtersKey = '';
  private revision = 0;

  /** Detect edits to selected rows and exclusions while a review is open. */
  track(): () => boolean {
    const revision = this.revision;
    return () => revision === this.revision && !this.empty;
  }

  get size(): number {
    if (this.mode === 'all')
      return Math.max(0, this.matched - this.excluded.size);
    if (this.mode === 'group')
      return Math.max(0, (this.group?.count ?? 0) - this.excluded.size);
    return this.ids.size;
  }

  get empty(): boolean {
    return this.size === 0;
  }

  clear(): void {
    this.revision++;
    this.mode = 'ids';
    this.ids.clear();
    this.excluded.clear();
    this.group = undefined;
    this.matched = 0;
  }

  selectAll(matched: number, filtersKey: string): void {
    this.clear();
    this.mode = 'all';
    this.matched = matched;
    this.filtersKey = filtersKey;
  }

  selectGroup(group: SelectionGroup, filtersKey: string): void {
    this.clear();
    this.mode = 'group';
    this.group = group;
    this.filtersKey = filtersKey;
  }

  isGroupSelected(key: string): boolean {
    return (
      (this.mode === 'group' && this.group?.key === key) || this.mode === 'all'
    );
  }

  /** A row can be toggled unless a different group is the whole selection. */
  canToggle(groupKey: string): boolean {
    return this.mode !== 'group' || this.group?.key === groupKey;
  }

  has(id: string, groupKey: string): boolean {
    if (this.mode === 'all') return !this.excluded.has(id);
    if (this.mode === 'group')
      return this.group?.key === groupKey && !this.excluded.has(id);
    return this.ids.has(id);
  }

  toggle(id: string, name: string, groupKey: string, filtersKey: string): void {
    if (!this.canToggle(groupKey)) return;
    this.revision++;
    if (this.mode === 'ids') {
      if (!this.ids.size) this.filtersKey = filtersKey;
      if (this.ids.has(id)) this.ids.delete(id);
      else this.ids.set(id, name);
      return;
    }
    if (this.excluded.has(id)) this.excluded.delete(id);
    else this.excluded.set(id, name);
    if (this.empty) this.clear();
  }

  /** The words for the bar and the dialog's first step. */
  describe(noun: { one: string; many: string }): string {
    const count = this.size.toLocaleString();
    const word = this.size === 1 ? noun.one : noun.many;
    if (this.mode === 'all') return `All ${count} matching ${word}`;
    if (this.mode === 'group')
      return `${count} ${word} in ${this.group?.label ?? 'this group'}`;
    return `${count} selected ${word}`;
  }
}

export interface BarAction {
  label: string;
  enabled: boolean;
  run: (trigger: HTMLElement) => void;
}

/** "Select all N", the selected count, Clear and the bulk actions. */
export function renderSelectionBar(options: {
  selection: WorkSelection;
  matched: number | undefined;
  noun: { one: string; many: string };
  actions: readonly BarAction[];
  selectAll: () => void;
  clear: () => void;
}): unknown {
  const { selection, matched, actions } = options;
  const all = selection.mode === 'all';
  return html`<div class="bulk-bar" role="group" aria-label="Selection">
    ${
      all
        ? html`<button type="button" class="btn" @click=${options.clear}>
            Clear all
          </button>`
        : html`<button
            type="button"
            class="btn"
            ?disabled=${!matched}
            @click=${options.selectAll}
          >
            Select all ${matched === undefined ? '' : matched.toLocaleString()}
          </button>`
    }
    <span class="meta selected-count" role="status"
      >${selection.size.toLocaleString()}
      selected${
        selection.excluded.size
          ? ` · ${selection.excluded.size.toLocaleString()} excluded`
          : ''
      }</span
    >
    <span class="spacer"></span>
    ${
      !selection.empty && !all
        ? html`<button type="button" class="btn text" @click=${options.clear}>
            Clear
          </button>`
        : nothing
    }
    ${actions.map(
      (action) =>
        html`<button
          type="button"
          class="btn"
          ?disabled=${!action.enabled}
          @click=${(event: Event) =>
            action.run(event.currentTarget as HTMLElement)}
        >
          ${action.label}
        </button>`
    )}
  </div>`;
}

/** One of the explicit scopes offered in the first step. */
export interface ScopeChoice {
  id: 'page' | 'group' | 'all' | 'ids';
  label: string;
  count: number;
  names?: readonly string[];
  request: () => WorkSelectionRequest;
}

export interface WorkDialogOptions {
  kind: WorkKind;
  action: WorkAction;
  title: string;
  /** The action as a verb for the confirm button: "Pause", "Stop". */
  verb: string;
  noun: { one: string; many: string };
  /** What will happen, shown above the frozen list. */
  sentence: string;
  scopes: readonly ScopeChoice[];
  initial?: ScopeChoice['id'];
  /** The filters moved since the selection was made. */
  stale?: boolean;
  /** Recheck a mounted page's scope before a review or a write. */
  isCurrent?: () => boolean;
  /** Refresh a changed group from the list before choosing a new scope. */
  reselect?: () => void;
  excluded?: readonly string[];
  /** Words for the receipts, by outcome. */
  receipts?: Partial<Record<WorkItemOutcome, string>>;
  /** Retry a list of ids only. */
  retry: (ids: string[]) => WorkSelectionRequest;
  done?: (progress: WorkProgress) => void;
}

type Step = 'scope' | 'preview' | 'receipts';

const RECEIPT_ORDER: readonly WorkItemOutcome[] = [
  'failed',
  'rejected',
  'changed',
  'applied',
  'already',
  'blocked',
];
const FAILURES: ReadonlySet<WorkItemOutcome> = new Set([
  'failed',
  'rejected',
  'changed',
]);

const REASONS: Record<string, string> = {
  no_permission: 'You do not have permission.',
  preset: 'Saved preset. Use it to create a flow.',
  code_flow_review_required:
    'Open the Code Mode flow to review activation or disable it.',
  shared_flow: 'Shared with this account. Only the owner can change it.',
  scope_changed: 'No longer matches the selection.',
  not_owner: 'Only its owner can change it.',
  has_dependents: 'Move or pause affected flows first.',
  last_eligible_runner: 'The last runner some flows can use.',
  not_running: 'Not running.',
  already_finished: 'Already finished.',
  retired: 'Retired.',
  revision_changed: 'Changed since the review.',
  expired: 'The review expired.',
  stop_failed: 'Could not stop this attempt.',
  not_found: 'No longer available.',
};

export function reasonText(reason: string | null | undefined): string {
  if (!reason) return '';
  return REASONS[reason] ?? reason.replace(/_/g, ' ');
}

const OUTCOME_WORDS: Record<WorkItemOutcome, string> = {
  eligible: 'Eligible',
  already: 'Already done',
  blocked: 'Blocked',
  applied: 'Done',
  changed: 'Changed',
  failed: 'Failed',
  rejected: 'Rejected',
};

function variantOf(outcome: WorkItemOutcome): StatusTone {
  if (outcome === 'failed' || outcome === 'rejected') return 'danger';
  if (outcome === 'changed' || outcome === 'blocked') return 'warning';
  if (outcome === 'applied' || outcome === 'eligible') return 'success';
  return 'neutral';
}

function deepActive(): HTMLElement | null {
  let active = document.activeElement as HTMLElement | null;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement as HTMLElement;
  return active;
}

function newKey(): string {
  return typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : Date.now().toString(36) + Math.random().toString(36).slice(2);
}

interface Section {
  outcome: WorkItemOutcome;
  items: WorkItem[];
  next: string | null;
  loading: boolean;
  failed: boolean;
  cursor: string | null;
  previous: Array<string | null>;
}

/** The three-step bulk change dialog. Opened by a page with `open(options)`. */
@customElement('work-selection-dialog')
export class WorkSelectionDialog extends LitElement {
  @state() private options?: WorkDialogOptions;
  @state() private step: Step = 'scope';
  @state() private scope: ScopeChoice['id'] = 'ids';
  @state() private preview?: WorkPreview;
  @state() private items: WorkItem[] = [];
  @state() private next: string | null = null;
  @state() private progress?: WorkProgress;
  @state() private sections: Section[] = [];
  @state() private busy = false;
  @state() private error = '';
  @state() private isOpen = false;
  private trigger: HTMLElement | null = null;
  private key = '';
  private request?: WorkSelectionRequest;
  private generation = 0;
  private lastResult?: WorkProgress;
  private cursor: string | null = null;
  private previous: Array<string | null> = [];
  @state() private applying = false;
  @state() private uncertain = false;

  disconnectedCallback(): void {
    this.generation++;
    this.isOpen = false;
    this.trigger = null;
    this.options = undefined;
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    this.busy = this.expired = this.applying = this.uncertain = false;
    this.request = this.preview = this.progress = this.lastResult = undefined;
    this.previous = [];
    this.cursor = this.next = null;
    this.items = [];
    this.sections = [];
    this.key = '';
    this.error = '';
  }

  private current(): boolean {
    const options = this.options;
    if (!options || options.stale || options.isCurrent?.() === false) {
      this.error = 'Filters changed. Select again.';
      return false;
    }
    return true;
  }

  private denied(error: unknown): boolean {
    if (![401, 403, 404].includes(readStatus(error) ?? 0)) return false;
    this.generation++;
    this.reset();
    this.step = 'scope';
    if (this.options)
      this.options = { ...this.options, stale: true, scopes: [], excluded: [] };
    this.error = 'This selection is no longer available. Check your access.';
    return true;
  }

  /** Open at step one, or at the review when only one scope makes sense. */
  open(options: WorkDialogOptions, trigger?: HTMLElement | null): void {
    this.trigger = trigger ?? deepActive();
    this.options = options;
    this.generation++;
    this.scope = options.initial ?? options.scopes[0]?.id ?? 'ids';
    this.step = 'scope';
    this.reset();
    this.isOpen = true;
    if (options.scopes.length === 1 && !options.stale) void this.review();
  }

  close(): void {
    if (this.applying) return;
    this.isOpen = false;
  }

  private get dialog(): SlDialog | null {
    return this.renderRoot.querySelector('sl-dialog');
  }

  private afterHide(event: Event): void {
    if (event.target !== this.dialog || this.isOpen) return;
    this.isOpen = false;
    this.generation++;
    const trigger = this.trigger;
    this.trigger = null;
    if (this.lastResult) this.options?.done?.(this.lastResult);
    this.reset();
    this.options = undefined;
    if (trigger?.isConnected) trigger.focus();
    this.dispatchEvent(new CustomEvent('work-selection-closed'));
  }

  private chosen(): ScopeChoice | undefined {
    return this.options?.scopes.find((scope) => scope.id === this.scope);
  }

  private async review(request?: WorkSelectionRequest): Promise<void> {
    if (this.busy || !this.current()) return;
    const choice = this.chosen();
    const body = request ?? choice?.request();
    if (!body) return;
    const generation = this.generation;
    this.request = body;
    this.busy = true;
    this.error = '';
    try {
      const preview = await previewSelection(body);
      if (generation !== this.generation) return;
      if (!this.current()) return;
      this.expired = this.uncertain = false;
      this.cursor = null;
      this.previous = [];
      this.preview = preview;
      this.items = preview.items_preview;
      this.next = preview.next_cursor;
      this.key = newKey();
      this.step = 'preview';
    } catch (error) {
      if (generation === this.generation && !this.denied(error))
        this.error =
          error instanceof Error ? error.message : 'Could not review this.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
  }

  private async moreItems(back = false): Promise<void> {
    if (!this.preview || this.busy) return;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    const cursor = back ? this.previous[this.previous.length - 1] : this.next;
    try {
      const page = await selectionItems(this.preview.id, cursor);
      if (generation !== this.generation) return;
      if (back) this.previous.pop();
      else this.previous.push(this.cursor);
      this.cursor = cursor;
      this.items = page.items;
      this.next = page.next_cursor;
      this.renderRoot.querySelector('.items')?.scrollTo(0, 0);
    } catch (error) {
      if (generation === this.generation && !this.denied(error))
        this.error = 'Could not load more of this list.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private get flowCounts(): { selected: number; matched: number } | undefined {
    const preview = this.preview;
    if (
      !preview ||
      this.options?.kind !== 'flow' ||
      this.request?.scope.type !== 'query'
    )
      return undefined;
    const matched =
      preview.eligible_count +
      preview.blocked_count +
      preview.already_count +
      preview.changed_count;
    return { selected: this.chosen()?.count ?? 0, matched };
  }

  private async apply(): Promise<void> {
    const counts = this.flowCounts;
    if (
      !this.preview ||
      this.busy ||
      this.expired ||
      (counts && counts.matched > counts.selected) ||
      !this.current()
    )
      return;
    const generation = this.generation;
    const id = this.preview.id;
    this.busy = this.applying = true;
    this.error = '';
    try {
      let progress: WorkProgress;
      try {
        progress = await applySelection(id, this.key);
      } catch (error) {
        if (generation !== this.generation || this.denied(error)) return;
        if (error instanceof SelectionExpiredError) throw error;
        // A dropped reply is ambiguous. Read the stored result before
        // offering to resume with the original idempotency key.
        progress = await selectionProgress(id);
      }
      for (let tries = 0; tries < 3 && progress.state === 'applying'; tries++) {
        if (generation !== this.generation) return;
        await new Promise((resolve) => setTimeout(resolve, 1000));
        if (generation !== this.generation) return;
        progress = await selectionProgress(id);
      }
      if (generation !== this.generation) return;
      if (progress.state === 'expired') throw new SelectionExpiredError();
      if (progress.state !== 'applied') {
        this.uncertain = true;
        this.error =
          progress.state === 'applying'
            ? 'Still in progress. Resume to check the remaining changes.'
            : 'Could not confirm the change. Try again.';
        return;
      }
      this.uncertain = false;
      this.lastResult = this.progress = progress;
      await this.loadReceipts(progress);
    } catch (error) {
      if (generation !== this.generation || this.denied(error)) return;
      this.expired = error instanceof SelectionExpiredError;
      this.uncertain = !this.expired;
      this.error = this.expired
        ? 'This review expired. Review the list again.'
        : 'Could not confirm the change. Try again.';
    } finally {
      if (generation === this.generation) this.applying = this.busy = false;
    }
  }

  @state() private expired = false;

  private async loadReceipts(progress: WorkProgress): Promise<void> {
    const counts = progress.counts;
    this.sections = RECEIPT_ORDER.filter((outcome) => counts[outcome] > 0).map(
      (outcome) => ({
        outcome,
        items: [],
        next: null,
        cursor: null,
        previous: [],
        loading: false,
        failed: false,
      })
    );
    this.step = 'receipts';
    const generation = this.generation;
    this.applying = this.busy = false;
    const reads = this.sections.map((section) =>
      this.readSection(section, 'retry')
    );
    await this.updateComplete;
    if (generation === this.generation)
      this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
    await Promise.all(reads);
  }

  private async readSection(
    section: Section,
    direction: 'retry' | 'next' | 'previous'
  ): Promise<void> {
    if (!this.progress || section.loading) return;
    const generation = this.generation;
    section.loading = true;
    const cursor =
      direction === 'previous'
        ? section.previous[section.previous.length - 1]
        : direction === 'next'
          ? section.next
          : section.cursor;
    this.requestUpdate();
    try {
      const page = await selectionItems(
        this.progress.id,
        cursor,
        section.outcome
      );
      if (generation !== this.generation) return;
      if (direction === 'previous') section.previous.pop();
      if (direction === 'next') section.previous.push(section.cursor);
      section.cursor = cursor;
      section.items = page.items;
      section.next = page.next_cursor;
      section.failed = false;
      this.renderRoot
        .querySelector('[data-outcome="' + section.outcome + '"] .items')
        ?.scrollTo(0, 0);
    } catch (error) {
      if (generation === this.generation && !this.denied(error))
        section.failed = true;
    } finally {
      section.loading = false;
      if (generation === this.generation) this.requestUpdate();
    }
  }

  /** Resolve the complete failure set independently of the visible receipt page. */
  private async retryFailed(): Promise<void> {
    const { options, progress, generation } = this;
    if (!options || !progress || this.busy || !this.current()) return;
    this.busy = true;
    this.error = '';
    const ids = new Set<string>();
    try {
      for (const section of this.sections) {
        if (!FAILURES.has(section.outcome)) continue;
        let cursor: string | null = null;
        const expected = ids.size + progress.counts[section.outcome];
        do {
          const page = await selectionItems(
            progress.id,
            cursor,
            section.outcome
          );
          if (generation !== this.generation) return;
          for (const row of page.items) {
            if (row.outcome !== section.outcome || ids.has(row.target_id))
              throw new Error('Invalid receipt');
            ids.add(row.target_id);
          }
          cursor = page.next_cursor;
          if (ids.size > expected) throw new Error('Unexpected receipt');
          if (cursor && !page.items.length)
            throw new Error('Empty receipt page');
        } while (cursor);
        if (ids.size !== expected) throw new Error('Incomplete receipts');
      }
    } catch (error) {
      if (generation === this.generation && !this.denied(error))
        this.error = 'Could not load the failed rows.';
      return;
    } finally {
      if (generation === this.generation) this.busy = false;
    }
    if (generation === this.generation && ids.size)
      await this.review(options.retry([...ids]));
  }

  private word(count: number): string {
    const noun = this.options?.noun ?? { one: 'item', many: 'items' };
    return count === 1 ? noun.one : noun.many;
  }

  private outcomeWord(outcome: WorkItemOutcome): string {
    return this.options?.receipts?.[outcome] ?? OUTCOME_WORDS[outcome];
  }

  private renderScope(): unknown {
    const options = this.options!;
    if (options.kind === 'run' && options.scopes.length === 1) {
      return html`<h2 class="step-title" tabindex="-1">
          Review running attempts
        </h2>
        <p class="meta">${this.chosen()?.label}</p>
        ${this.busy ? html`<p role="status">Checking all matching pages…</p>` : nothing}
        <div slot="footer" class="footer">
          <button class="btn" @click=${() => this.close()}>Cancel</button>
          <button
            class="btn primary"
            ?disabled=${this.busy || options.stale}
            @click=${() => void this.review()}
          >
            Review again
          </button>
        </div>`;
    }
    return html`<h2 class="step-title" tabindex="-1">Choose what to change</h2>
      <p class="meta">Step 1 of 3</p>
      ${
        options.stale && !this.error
          ? html`<p class="error" role="alert">
              Filters changed. Select again.
            </p>`
          : nothing
      }
      <fieldset ?disabled=${options.stale || this.busy}>
        <legend class="visually-hidden">Scope</legend>
        ${options.scopes.map(
          (scope) =>
            html`<label class="choice">
              <input
                type="radio"
                name="scope"
                .checked=${scope.id === this.scope}
                ?disabled=${!scope.count}
                @change=${() => (this.scope = scope.id)}
              />
              <span
                ><b>${scope.label}</b>
                <span class="meta"
                  >${scope.count.toLocaleString()}
                  ${this.word(scope.count)}${
                    scope.names?.length
                      ? ': ' +
                        scope.names.slice(0, 5).join(', ') +
                        (scope.names.length > 5
                          ? ` and ${scope.names.length - 5} more`
                          : '')
                      : ''
                  }</span
                ></span
              >
            </label>`
        )}
      </fieldset>
      ${
        options.excluded?.length
          ? html`<p class="meta">
              Excluded:
              ${options.excluded.slice(0, 5).join(', ')}${
                options.excluded.length > 5
                  ? ` and ${options.excluded.length - 5} more`
                  : ''
              }.
            </p>`
          : nothing
      }
      <div slot="footer" class="footer">
        <button type="button" class="btn" @click=${() => this.close()}>
          Cancel
        </button>
        <button
          type="button"
          class="btn primary"
          ?disabled=${options.stale || this.busy || !this.chosen()?.count}
          @click=${() => void this.review()}
        >
          Review ${(this.chosen()?.count ?? 0).toLocaleString()}
          ${this.word(this.chosen()?.count ?? 0)}
        </button>
      </div>`;
  }

  private renderItem(item: WorkItem, outcome = item.outcome): unknown {
    const subject =
      item.subject ||
      (this.options?.kind === 'run' && item.name
        ? 'Run ' + item.target_id.slice(-8)
        : '');
    return html`<li class="item">
      <span class="grow"
        ><span class="item-name">${item.name || 'Unavailable'}</span>${
          subject ? html`<span class="meta">${subject}</span>` : nothing
        }${
          item.reason &&
          reasonText(item.reason) !== this.outcomeWord(outcome) + '.'
            ? html`<span class="meta">${reasonText(item.reason)}</span>`
            : nothing
        }</span
      >
      ${statusBadge(this.outcomeWord(outcome), variantOf(outcome))}
    </li>`;
  }

  private renderPreview(): unknown {
    const options = this.options!;
    const preview = this.preview!;
    const eligible = preview.eligible_count;
    const changed = preview.changed_count > 0;
    const query = this.request?.scope.type === 'query';
    const excluded = this.request?.exclude_ids.length ?? 0;
    const counts = this.flowCounts;
    const expanded = counts && counts.matched > counts.selected;
    const reselect = expanded || (this.expired && query && !!options.reselect);
    const facts = [
      `${eligible.toLocaleString()} eligible`,
      `${preview.already_count.toLocaleString()} ${this.outcomeWord('already').toLowerCase()}`,
      `${preview.blocked_count.toLocaleString()} blocked`,
      `${preview.changed_count.toLocaleString()} changed`,
    ];
    return html`<h2 class="step-title" tabindex="-1">Review the exact list</h2>
      <p class="meta">Step 2 of 3 · ${facts.join(' · ')}</p>
      <p>${options.sentence}</p>
      ${counts ? html`<p class="meta">${this.chosen()?.label}${excluded ? ' · ' + excluded.toLocaleString() + ' excluded' : ''}</p>` : nothing}
      ${counts && counts.matched < counts.selected ? html`<p role="status">${counts.matched.toLocaleString()} of ${counts.selected.toLocaleString()} selected flows still match.</p>` : nothing}
      ${expanded ? html`<p class="error" role="alert">More flows match than you selected. Select again.</p>` : nothing}
      ${options.kind === 'run' ? html`<p class="meta">${this.request?.scope.type === 'ids' ? 'Only the selected attempts' : this.chosen()?.label + ' · All matching pages'}${!eligible ? ' · No eligible attempts to stop' : ''}</p>` : nothing}
      ${
        changed
          ? html`<p class="error" role="alert">
              Some ${options.noun.many} changed. Review the list again.
            </p>`
          : nothing
      }
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      ${this.applying ? html`<p role="status">Applying changes…</p>` : nothing}
      <ul class="items" aria-label="Frozen list">
        ${this.items.map((item) => this.renderItem(item))}
      </ul>
      ${this.previous.length ? html`<button class="btn" ?disabled=${this.busy} @click=${() => void this.moreItems(true)}>Previous</button>` : nothing}
      ${
        this.next
          ? html`<button
              type="button"
              class="btn"
              ?disabled=${this.busy}
              @click=${() => void this.moreItems()}
            >
              Show more
            </button>`
          : nothing
      }
      <p class="meta">
        Only eligible ${options.noun.many} in this review can change. New
        matches after this review are not added.
      </p>
      <div slot="footer" class="footer">
        <button
          type="button"
          class="btn"
          ?disabled=${this.applying}
          ?hidden=${!eligible && !changed && !this.expired && options.kind === 'run'}
          @click=${() => this.close()}
        >
          ${this.uncertain ? 'Close' : 'Cancel'}
        </button>
        ${
          reselect
            ? html`<button
                type="button"
                class="btn primary"
                ?disabled=${this.busy}
                @click=${() => {
                  this.close();
                  options.reselect?.();
                }}
              >
                Select again
              </button>`
            : !eligible && !changed && !this.expired && options.kind === 'run'
              ? html`<button
                  type="button"
                  class="btn primary confirm"
                  @click=${() => this.close()}
                >
                  Done
                </button>`
              : changed || this.expired
                ? html`<button
                    type="button"
                    class="btn primary"
                    ?disabled=${this.busy}
                    @click=${() => {
                      void this.review(this.request);
                    }}
                  >
                    Review again
                  </button>`
                : html`<button
                    type="button"
                    class="btn primary confirm"
                    ?disabled=${this.busy || !eligible}
                    @click=${() => void this.apply()}
                  >
                    ${this.uncertain ? 'Resume' : options.verb}
                    ${eligible.toLocaleString()} ${this.word(eligible)}
                  </button>`
        }
      </div>`;
  }

  private renderReceipts(): unknown {
    const counts = this.progress!.counts;
    const failures = RECEIPT_ORDER.filter(
      (outcome) => FAILURES.has(outcome) && (counts[outcome] ?? 0) > 0
    );
    const summary = RECEIPT_ORDER.filter((o) => (counts[o] ?? 0) > 0).map(
      (o) =>
        `${counts[o].toLocaleString()} ${this.outcomeWord(o).toLowerCase()}`
    );
    return html`<h2 class="step-title" tabindex="-1">Receipts</h2>
      <p class="meta">
        Step 3 of 3 · ${summary.join(' · ') || 'Nothing changed'}
      </p>
      ${
        failures.length
          ? html`<p class="error" role="alert">
              Some changes failed. Retry these only.
            </p>`
          : nothing
      }
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      ${this.sections.map(
        (section) =>
          html`<section class="receipts" data-outcome=${section.outcome}>
            <h3>
              ${this.outcomeWord(section.outcome)}
              <span class="meta"
                >${(counts[section.outcome] ?? 0).toLocaleString()}</span
              >
            </h3>
            ${section.loading ? html`<p role="status">Loading receipts…</p>` : nothing}
            ${section.failed ? html`<p role="alert">Could not load receipts. <button class="btn" @click=${() => void this.readSection(section, 'retry')}>Retry</button></p>` : nothing}
            <ul class="items">
              ${section.items.map((item) =>
                this.renderItem(item, section.outcome)
              )}
            </ul>
            ${section.previous.length ? html`<button class="btn" ?disabled=${section.loading} @click=${() => void this.readSection(section, 'previous')}>Previous</button>` : nothing}
            ${
              section.next
                ? html`<button
                    type="button"
                    class="btn"
                    ?disabled=${section.loading}
                    @click=${() => void this.readSection(section, 'next')}
                  >
                    Show more
                  </button>`
                : nothing
            }
          </section>`
      )}
      <div slot="footer" class="footer">
        ${
          failures.length
            ? html`<button
                type="button"
                class="btn retry"
                ?disabled=${this.busy}
                @click=${() => void this.retryFailed()}
              >
                Retry these only
              </button>`
            : nothing
        }
        <button type="button" class="btn primary" @click=${() => this.close()}>
          Done
        </button>
      </div>`;
  }

  render(): unknown {
    const options = this.options;
    return html`<sl-dialog
      label=${options?.title ?? ''}
      ?open=${this.isOpen}
      @sl-request-close=${(event: CustomEvent<{ source: string }>) => {
        if (this.applying) event.preventDefault();
      }}
      @sl-after-hide=${this.afterHide}
      @sl-hide=${(event: Event) => {
        if (event.target === this.dialog) this.isOpen = false;
      }}
    >
      ${
        !options
          ? nothing
          : this.step === 'scope'
            ? html`${this.renderScope()}${
                this.error
                  ? html`<p class="error" role="alert">${this.error}</p>`
                  : nothing
              }`
            : this.step === 'preview' && this.preview
              ? this.renderPreview()
              : this.step === 'receipts' && this.progress
                ? this.renderReceipts()
                : nothing
      }
    </sl-dialog>`;
  }

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        --hit: 32px;
      }
      sl-dialog::part(panel) {
        background: var(--console-surface-raised, var(--console-surface));
        width: min(36rem, 100vw);
      }
      sl-dialog::part(close-button__base) {
        min-width: var(--hit);
        min-height: var(--hit);
      }
      sl-dialog::part(title) {
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      sl-dialog::part(body) {
        font-size: var(--console-text-body);
      }
      h2 {
        margin: 0;
        font-size: var(--console-text-card-title);
        font-weight: 600;
      }
      h2[tabindex='-1']:focus {
        outline: none;
      }
      h3 {
        margin: var(--sl-spacing-medium) 0 var(--sl-spacing-x-small);
        font-size: var(--console-text-body);
        font-weight: 600;
      }
      p {
        margin: var(--sl-spacing-x-small) 0 var(--sl-spacing-small);
      }
      .meta {
        font-size: var(--console-text-meta);
        color: var(--console-meta-color);
      }
      .error {
        color: var(--console-body-color);
        font-weight: 500;
      }
      fieldset {
        border: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-direction: column;
        gap: var(--sl-spacing-x-small);
      }
      .choice {
        display: flex;
        align-items: flex-start;
        gap: var(--sl-spacing-small);
        min-height: var(--hit);
        padding: var(--sl-spacing-x-small) 0;
        cursor: pointer;
      }
      .choice input {
        margin-top: 3px;
        accent-color: var(--console-action);
      }
      .choice .meta {
        display: block;
      }
      .items {
        list-style: none;
        margin: 0;
        padding: 0;
        max-height: 18rem;
        overflow: auto;
      }
      .item {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 2.5rem;
        padding: 0.5rem 0;
        border-top: 1px solid var(--console-hairline);
      }
      .item:first-child {
        border-top: none;
      }
      .item .meta {
        display: block;
      }
      .grow {
        flex: 1;
        min-width: 0;
        overflow-wrap: anywhere;
      }
      .footer {
        display: flex;
        justify-content: flex-end;
        gap: var(--sl-spacing-small);
        flex-wrap: wrap;
      }
      .btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        min-height: var(--hit);
        min-width: var(--hit);
        box-sizing: border-box;
        padding: 0 var(--sl-spacing-medium);
        border: 1px solid var(--console-button-border);
        border-radius: var(--sl-border-radius-medium);
        background: var(--console-button-face);
        color: inherit;
        font: inherit;
        font-size: var(--console-text-meta);
        font-weight: 500;
        cursor: pointer;
      }
      .btn[hidden] {
        display: none;
      }
      .btn[disabled] {
        opacity: 0.55;
        cursor: default;
      }
      .btn.primary {
        background: var(--console-action);
        border-color: var(--console-action);
        color: var(--sl-color-neutral-0);
      }
      .visually-hidden {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip: rect(0 0 0 0);
      }
      @media (max-width: 767px), (pointer: coarse) {
        :host {
          --hit: 44px;
        }
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
        sl-dialog::part(body) {
          flex: 1;
          overflow: auto;
        }
        sl-dialog::part(footer) {
          padding-bottom: max(
            var(--sl-spacing-medium),
            env(safe-area-inset-bottom)
          );
        }
        .items {
          max-height: none;
        }
        .footer .btn {
          flex: 1;
        }
      }
    `,
    reducedMotionStyles,
  ];
}

declare global {
  interface HTMLElementTagNameMap {
    'work-selection-dialog': WorkSelectionDialog;
  }
}
