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
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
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
  not_owner: 'Only its owner can change it.',
  has_dependents: 'Move or pause affected flows first.',
  last_eligible_runner: 'The last runner some flows can use.',
  not_running: 'Not running.',
  already_finished: 'Already finished.',
  retired: 'Retired.',
  revision_changed: 'Changed since the review.',
  expired: 'The review expired.',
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

function variantOf(outcome: WorkItemOutcome): string {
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

  /** Open at step one, or at the review when only one scope makes sense. */
  open(options: WorkDialogOptions, trigger?: HTMLElement | null): void {
    this.trigger = trigger ?? deepActive();
    this.options = options;
    this.generation++;
    this.scope = options.initial ?? options.scopes[0]?.id ?? 'ids';
    this.step = 'scope';
    this.preview = undefined;
    this.progress = undefined;
    this.sections = [];
    this.items = [];
    this.error = '';
    this.isOpen = true;
    if (options.scopes.length === 1 && !options.stale) void this.review();
  }

  close(): void {
    this.isOpen = false;
  }

  private get dialog(): SlDialog | null {
    return this.renderRoot.querySelector('sl-dialog');
  }

  private afterHide(event: Event): void {
    if (event.target !== this.dialog) return;
    this.isOpen = false;
    this.generation++;
    const trigger = this.trigger;
    this.trigger = null;
    if (this.progress && this.options?.done) this.options.done(this.progress);
    if (trigger?.isConnected) trigger.focus();
    this.dispatchEvent(new CustomEvent('work-selection-closed'));
  }

  private chosen(): ScopeChoice | undefined {
    return this.options?.scopes.find((scope) => scope.id === this.scope);
  }

  private async review(request?: WorkSelectionRequest): Promise<void> {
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
      this.preview = preview;
      this.items = preview.items_preview;
      this.next = preview.next_cursor;
      this.key = newKey();
      this.step = 'preview';
    } catch (error) {
      if (generation === this.generation)
        this.error =
          error instanceof Error ? error.message : 'Could not review this.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
  }

  private async moreItems(): Promise<void> {
    if (!this.preview || !this.next || this.busy) return;
    const generation = this.generation;
    this.busy = true;
    try {
      const page = await selectionItems(this.preview.id, this.next);
      if (generation !== this.generation) return;
      this.items = [...this.items, ...page.items];
      this.next = page.next_cursor;
    } catch {
      if (generation === this.generation)
        this.error = 'Could not load more of this list.';
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  private async apply(): Promise<void> {
    if (!this.preview || this.busy) return;
    const generation = this.generation;
    const id = this.preview.id;
    this.busy = true;
    this.error = '';
    let progress: WorkProgress | undefined;
    try {
      progress = await applySelection(id, this.key);
    } catch (error) {
      if (generation !== this.generation) return;
      if (error instanceof SelectionExpiredError) {
        this.busy = false;
        this.error = 'This review expired. Review the list again.';
        this.preview = { ...this.preview, changed_count: 0 };
        this.expired = true;
        return;
      }
      // The connection may have dropped after the server accepted the
      // change. Read progress; the same key replays stored receipts.
      try {
        progress = await selectionProgress(id);
      } catch {
        this.busy = false;
        this.error = 'Could not confirm the change. Try again.';
        return;
      }
      if (progress.state === 'previewed') {
        this.busy = false;
        this.error = 'Could not confirm the change. Try again.';
        return;
      }
    }
    while (
      progress &&
      progress.state === 'applying' &&
      generation === this.generation
    ) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (generation !== this.generation) return;
      try {
        progress = await selectionProgress(id);
      } catch {
        // Keep polling: completed items are kept by the server.
      }
    }
    if (generation !== this.generation || !progress) return;
    this.progress = progress;
    this.busy = false;
    await this.loadReceipts(progress);
  }

  @state() private expired = false;

  private async loadReceipts(progress: WorkProgress): Promise<void> {
    const generation = this.generation;
    const counts = progress.counts as unknown as Record<string, number>;
    const sections: Section[] = RECEIPT_ORDER.filter(
      (outcome) => (counts[outcome] ?? 0) > 0
    ).map((outcome) => ({ outcome, items: [], next: null, loading: true }));
    this.sections = sections;
    this.step = 'receipts';
    await Promise.all(
      sections.map(async (section) => {
        try {
          const page = await selectionItems(progress.id, null, section.outcome);
          section.items = page.items;
          section.next = page.next_cursor;
        } catch {
          section.next = null;
        }
        section.loading = false;
      })
    );
    if (generation !== this.generation) return;
    this.sections = [...sections];
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>('.step-title')?.focus();
  }

  private async moreReceipts(section: Section): Promise<void> {
    if (!this.progress || !section.next || section.loading) return;
    section.loading = true;
    this.requestUpdate();
    try {
      const page = await selectionItems(
        this.progress.id,
        section.next,
        section.outcome
      );
      section.items = [...section.items, ...page.items];
      section.next = page.next_cursor;
    } catch {
      this.error = 'Could not load more receipts.';
    }
    section.loading = false;
    this.sections = [...this.sections];
  }

  /** Every failed, rejected or changed id, following all their pages. */
  private async failedIds(): Promise<string[]> {
    const ids: string[] = [];
    for (const section of this.sections) {
      if (!FAILURES.has(section.outcome)) continue;
      while (section.next && this.progress) {
        const page = await selectionItems(
          this.progress.id,
          section.next,
          section.outcome,
          100
        );
        section.items.push(...page.items);
        section.next = page.next_cursor;
      }
      ids.push(...section.items.map((item) => item.target_id));
    }
    return ids;
  }

  private async retryFailed(): Promise<void> {
    if (!this.options || this.busy) return;
    this.busy = true;
    let ids: string[];
    try {
      ids = await this.failedIds();
    } catch {
      this.busy = false;
      this.error = 'Could not load the failed rows.';
      return;
    }
    this.busy = false;
    this.progress = undefined;
    this.sections = [];
    this.expired = false;
    await this.review(this.options.retry(ids));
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
    return html`<h2 class="step-title" tabindex="-1">Choose what to change</h2>
      <p class="meta">Step 1 of 3</p>
      ${
        options.stale
          ? html`<p class="error" role="alert">
              Filters changed. Select again.
            </p>`
          : nothing
      }
      <fieldset ?disabled=${options.stale}>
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
    return html`<li class="item">
      <span class="grow"
        ><span class="item-name">${item.name}</span>${
          item.subject
            ? html`<span class="meta">${item.subject}</span>`
            : nothing
        }${
          item.reason
            ? html`<span class="meta">${reasonText(item.reason)}</span>`
            : nothing
        }</span
      >
      <sl-badge class="chip" pill variant=${variantOf(outcome)}
        >${this.outcomeWord(outcome)}</sl-badge
      >
    </li>`;
  }

  private renderPreview(): unknown {
    const options = this.options!;
    const preview = this.preview!;
    const eligible = preview.eligible_count;
    const changed = preview.changed_count > 0;
    const facts = [
      `${eligible.toLocaleString()} eligible`,
      `${preview.already_count.toLocaleString()} already done`,
      `${preview.blocked_count.toLocaleString()} blocked`,
      `${preview.changed_count.toLocaleString()} changed`,
    ];
    return html`<h2 class="step-title" tabindex="-1">Review the exact list</h2>
      <p class="meta">Step 2 of 3 · ${facts.join(' · ')}</p>
      <p>${options.sentence}</p>
      ${
        changed
          ? html`<p class="error" role="alert">
              Some ${options.noun.many} changed. Review the list again.
            </p>`
          : nothing
      }
      ${this.error ? html`<p class="error" role="alert">${this.error}</p>` : nothing}
      <ul class="items" aria-label="Frozen list">
        ${this.items.map((item) => this.renderItem(item))}
      </ul>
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
        Only the listed ${options.noun.many} change. New matches after this
        review are not added.
      </p>
      <div slot="footer" class="footer">
        <button type="button" class="btn" @click=${() => this.close()}>
          Cancel
        </button>
        ${
          changed || this.expired
            ? html`<button
                type="button"
                class="btn primary"
                ?disabled=${this.busy}
                @click=${() => {
                  this.expired = false;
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
                ${options.verb} ${eligible.toLocaleString()}
                ${this.word(eligible)}
              </button>`
        }
      </div>`;
  }

  private renderReceipts(): unknown {
    const counts = this.progress!.counts as unknown as Record<string, number>;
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
            <ul class="items">
              ${section.items.map((item) =>
                this.renderItem(item, section.outcome)
              )}
            </ul>
            ${
              section.next
                ? html`<button
                    type="button"
                    class="btn"
                    ?disabled=${section.loading}
                    @click=${() => void this.moreReceipts(section)}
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
        if (this.busy && this.step === 'preview') event.preventDefault();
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
      h2:focus {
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
          max-height: 92vh;
          margin-top: auto;
          border-radius: var(--sl-border-radius-large)
            var(--sl-border-radius-large) 0 0;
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
