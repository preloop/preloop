import { LitElement, html, css, nothing, unsafeCSS } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  BRIEFING_RANGES,
  sectionQuery,
  storedRange,
  type BriefingRange,
} from '../../console-briefing-api';
import { type ConsoleReadCache, readStatus } from '../../console-read-cache';
import { ConfirmDialog } from '../../components/confirm-dialog';
import {
  enterConsolePage,
  focusConsoleHeading,
} from '../../console-transition';
import {
  defaults,
  deliveryRead,
  deliveryResource,
  readDefinition,
  reviewDefinition,
  sources,
  type Choice,
  type Definition,
  type Kind,
  type Rule,
} from '../../delivery-definition-api';
import type {
  PreventResult,
  RouterCommands,
  RouterLocation,
} from '../../router';
import consoleStyles from '../../styles/console-styles.css?inline';
import { reducedMotionStyles } from '../../styles/reduced-motion';
import { returningToOverview } from '../../utils/console-preferences';
import { pageTitle } from '../../utils/page-title';
import { outputWords, rangeOption } from '../../utils/briefing-format';
import { mountReports, reportStyles } from './reports-page';

const title = 'What counts as delivery?';
const pageSize = 50;
const hints: Record<Kind, string> = {
  merge:
    'Count each recorded merge once. Opening a request or posting a review does not count.',
  issue:
    'Use the tracker’s close date. When missing, use the first known update while closed and mark the date as estimated.',
  tool: 'Count successful audited calls by exposed tool name. Calls sharing that name count together. A held call needs a successful execution.',
  session:
    'Count a session once when it has an end time. This does not imply its work succeeded.',
  artifact:
    'Count each published session file of this type once. File contents stay private.',
  approval:
    'Count each request once when a person approves it on this workflow. Automatic decisions, bypasses and answers to questions are excluded.',
};

function matches(a: Rule, b: Rule): boolean {
  return a.kind === b.kind && (a.target === b.target || !a.target || !b.target);
}
function summary(rule: Rule): string {
  return rule.available
    ? sources[rule.kind][0] + ' · ' + rule.label
    : 'Source unavailable';
}

@customElement('delivery-definition-view')
export class DeliveryDefinitionView extends LitElement {
  static styles = [
    unsafeCSS(consoleStyles),
    reportStyles,
    reducedMotionStyles,
    css`
      :host {
        display: block;
      }
      .page {
        padding-bottom: var(--sl-spacing-3x-large);
      }
      h1 {
        margin: 0;
        font-size: var(--console-text-h1);
        line-height: 1.25;
        font-weight: 600;
      }
      p {
        margin: var(--sl-spacing-small) 0;
      }
      .line,
      article,
      .heading,
      .row-actions {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-medium);
      }
      .line,
      .heading {
        justify-content: space-between;
        flex-wrap: wrap;
      }
      .heading {
        margin: var(--sl-spacing-small) 0 var(--sl-spacing-large);
      }
      .heading p {
        margin: var(--sl-spacing-2x-small) 0 0;
      }
      .line > *,
      article > * {
        min-width: 0;
      }
      .record-panel {
        margin: 0;
      }
      article {
        padding: var(--sl-spacing-medium) 0;
      }
      article > div:first-of-type {
        flex: 1;
      }
      .row-actions {
        gap: var(--sl-spacing-small);
        margin-left: auto;
      }
      .row-actions button {
        color: var(--console-link-color);
        border: none;
        background: none;
      }
      .row-actions button:hover {
        text-decoration: underline;
      }
      article sl-icon {
        flex: none;
        font-size: var(--console-text-section);
        color: var(--console-meta-color);
      }
      .foot {
        border-top: 1px solid var(--console-hairline);
        padding-top: var(--sl-spacing-small);
      }
      .total {
        font-size: var(--console-stat-value);
        font-variant-numeric: tabular-nums;
        font-weight: 600;
      }
      .sample {
        padding-block: var(--sl-spacing-small);
        border-top: 1px solid var(--console-hairline);
      }
      .sample time {
        font-variant-numeric: tabular-nums;
      }
      .records-page .back,
      .reports .report {
        display: inline-flex;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        min-height: var(--hit);
      }

      .records-page summary {
        min-height: var(--hit);
      }
      .records-page summary::before {
        content: '›';
        margin-right: var(--sl-spacing-x-small);
      }
      details[open] > summary::before {
        transform: rotate(90deg);
      }
      .reports dialog {
        box-sizing: border-box;
      }
      .reports dialog label,
      .dialog-body {
        min-width: 0;
      }
      .reports dialog select,
      .reports dialog input {
        min-width: 0;
        max-width: 100%;
      }
      .records-page sl-button::part(base) {
        min-height: var(--hit);
        align-items: center;
      }
      .skeleton {
        height: var(--sl-spacing-medium);
        width: 74%;
        border-radius: var(--sl-border-radius-small);
        background: var(--console-hairline);
        margin-block: var(--sl-spacing-large);
      }
      .skeleton:nth-child(even) {
        width: 53%;
      }
      .note {
        max-width: var(--console-reading-width);
      }
      @media (max-width: 767px), (pointer: coarse) {
        .records-page {
          --hit: 44px;
        }
        .record-panel,
        .records-page aside {
          padding: var(--sl-spacing-medium);
        }
        .reports .record-grid {
          gap: var(--sl-spacing-medium);
        }
      }
      @media (max-width: 540px) {
        article {
          flex-wrap: wrap;
          gap: var(--sl-spacing-x-small) var(--sl-spacing-small);
        }
        .row-actions {
          flex-basis: 100%;
          justify-content: end;
        }
        .heading {
          gap: var(--sl-spacing-small);
        }
        .reports dialog footer {
          flex-wrap: nowrap;
        }
      }
    `,
  ];
  @state() private saved?: Definition;
  @state() private preview?: Definition;
  @state() private draft?: Rule[];
  @state() private range = storedRange();
  @state() private loading = true;
  @state() private saving = false;
  @state() private error = '';
  @state() private notice = '';
  @state() private modal?: 'edit' | 'save';
  @state() private kind: Kind = 'merge';
  @state() private choices?: Choice[];
  @state() private total?: number;
  @state() private selected?: Choice;
  @state() private choiceError = false;
  @state() private refreshingChoices = false;
  @state() private search = '';
  @state() private offset = 0;
  private editing = -1;
  private request?: AbortController;
  private selector?: AbortController;
  private searchTimer?: number;
  private cache?: ConsoleReadCache;
  private cleanup: Array<() => void> = [];

  connectedCallback(): void {
    super.connectedCallback();
    document.title = pageTitle(title);
    mountReports(
      this,
      (session) => {
        this.range = storedRange();
        this.cache = session.cache;
        this.cleanup.push(this.cache.onDispose(() => this.deny()));
        void this.load();
      },
      () => this.deny()
    );
  }

  protected firstUpdated(): void {
    this.cleanup.push(
      enterConsolePage(this.renderRoot.querySelector('.page')!)
    );
    focusConsoleHeading(this.renderRoot.querySelector('h1')!);
  }

  /** The frame warning covers agent work. Local edits need their own choice. */
  async onBeforeLeave(
    _next: RouterLocation,
    commands: RouterCommands
  ): Promise<PreventResult | undefined> {
    if (!returningToOverview() || !this.draft) return;
    if (this.saving) return commands.prevent();
    // The global frame warning may still be closing. Keep this question
    // with the draft so leaving or losing the page also dismisses it.
    const dialog = new ConfirmDialog();
    this.renderRoot.append(dialog);
    try {
      const discard = await dialog.ask({
        title: 'Discard delivery changes?',
        message: 'Your changes to the delivery definition have not been saved.',
        cancelLabel: 'Stay',
        confirmLabel: 'Discard changes',
        variant: 'danger',
        consoleForm: true,
        signal: this.request?.signal,
      });
      if (!discard) return commands.prevent();
    } finally {
      dialog.remove();
    }
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.cache = undefined;
    this.request?.abort();
    this.selector?.abort();
    clearTimeout(this.searchTimer);
    this.cleanup.splice(0).forEach((f) => f());
  }

  private deny(): void {
    this.request?.abort();
    this.closeDialog();
    this.saved = this.draft = this.preview = undefined;
    this.loading = this.saving = false;
    this.error = 'denied';
    this.notice = '';
  }

  private get rows(): Rule[] {
    return this.draft ?? this.saved?.rules ?? [];
  }
  private get result() {
    return this.draft ? this.preview?.result : this.saved?.result;
  }
  private get valid(): boolean {
    return this.rows.length > 0 && this.rows.every((r) => r.available);
  }
  private get dialog(): HTMLDialogElement | null {
    return this.renderRoot.querySelector('dialog');
  }
  private async focusOn(selector: string): Promise<void> {
    await this.updateComplete;
    this.renderRoot.querySelector<HTMLElement>(selector)?.focus();
  }

  private async load(): Promise<void> {
    if (!this.cache || this.cache.disposed) return;
    this.request?.abort();
    const { signal } = (this.request = new AbortController());
    this.draft = this.preview = undefined;
    this.error = this.notice = '';
    this.loading = true;
    const { hit, refresh } = this.cache.read(
      { resource: deliveryResource + '.definition', range: this.range },
      (inner) => readDefinition(this.range, inner),
      signal
    );
    this.saved = hit?.value;
    try {
      const fresh = await refresh;
      if (!signal.aborted) this.saved = fresh;
    } catch (e) {
      if (signal.aborted) return;
      if ([401, 403].includes(readStatus(e) ?? 0)) return this.deny();
      this.error = 'read';
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private async change(rows: Rule[], save = false): Promise<void> {
    if (!this.isConnected || !this.saved?.can_manage || this.saving) return;
    this.request?.abort();
    const { signal } = (this.request = new AbortController());
    this.error = this.notice = '';
    this.draft = rows;
    if (!save) this.preview = undefined;
    this.loading = false;
    if (!this.valid) return;
    this.saving = save;
    this.loading = true;
    if (save) this.cache?.invalidateList(deliveryResource);
    try {
      const data = await reviewDefinition(
        this.range,
        this.saved,
        rows,
        save,
        signal
      );
      if (signal.aborted) return;
      if (save) {
        this.cache?.invalidateList(deliveryResource);
        this.saved = data;
        this.draft = this.preview = undefined;
        this.notice = 'Saved. Home now uses this definition.';
        this.closeDialog();
        void this.focusOn('#receipt');
      } else this.preview = data;
    } catch (e) {
      if (signal.aborted) return;
      const code = readStatus(e);
      if (code === 401 || code === 403) return this.deny();
      this.closeDialog();
      this.error =
        code === 409
          ? 'conflict'
          : code === 422
            ? 'invalid'
            : save
              ? 'unknown'
              : 'preview';
      void this.focusOn('#problem');
    } finally {
      if (!signal.aborted) this.saving = this.loading = false;
    }
  }

  private async openDialog(mode: 'edit' | 'save', index = -1): Promise<void> {
    this.editing = index;
    this.modal = mode;
    if (mode === 'edit') {
      const rule = this.rows[index];
      const available = this.saved!.available;
      this.kind =
        rule?.kind ??
        available.find((k) => !this.rows.some((r) => r.kind === k)) ??
        available[0];
      this.startChoices(rule);
    }
    await this.updateComplete;
    this.dialog?.showModal();
    this.dialog
      ?.querySelector<HTMLElement>(mode === 'edit' ? 'select' : '#cancel')
      ?.focus();
  }
  private closeDialog(): void {
    this.selector?.abort();
    clearTimeout(this.searchTimer);
    this.dialog?.close();
    this.modal = undefined;
    this.search = '';
    this.selected = this.choices = this.total = undefined;
  }
  private startChoices(rule?: Rule): void {
    this.search = '';
    // A vanished project must never silently become all projects.
    this.selected =
      rule && !rule.available
        ? undefined
        : (rule ?? defaults.find((r) => r.kind === this.kind));
    void this.loadChoices(0);
  }
  private async loadChoices(offset: number): Promise<void> {
    if (!this.isConnected) return;
    clearTimeout(this.searchTimer);
    this.selector?.abort();
    const { signal } = (this.selector = new AbortController());
    this.offset = offset;
    this.choiceError = false;
    this.choices = this.total = undefined;
    const filters = { kind: this.kind, search: this.search };
    const query = sectionQuery(this.range, filters);
    const getPage = (inner: AbortSignal) =>
      deliveryRead<{ items: Choice[] }>(
        'options?' + query + '&offset=' + offset,
        inner
      );
    const getCount = (inner: AbortSignal) =>
      deliveryRead<{ total: number }>('options/count?' + query, inner);
    // Keep typed searches out of the shared cache.
    const cache = this.search ? undefined : this.cache;
    const resource = deliveryResource + '.options';
    const pageRead = cache?.read(
      { resource, filters: { kind: this.kind, offset } },
      getPage,
      signal
    );
    const countRead = cache?.read(
      { resource: resource + '.count', filters: { kind: this.kind } },
      getCount,
      signal
    );
    this.choices = pageRead?.hit?.value.items;
    this.total = countRead?.hit?.value.total;
    this.refreshingChoices = true;
    const page = pageRead?.refresh ?? getPage(signal);
    const count = countRead?.refresh ?? getCount(signal);
    try {
      const [data, counts] = await Promise.all([page, count]);
      if (signal.aborted) return;
      this.choices = data.items;
      this.total = counts.total;
    } catch (e) {
      if (signal.aborted) return;
      if ([401, 403].includes(readStatus(e) ?? 0)) return this.deny();
      this.choiceError = true;
    } finally {
      if (!signal.aborted) this.refreshingChoices = false;
    }
  }
  private find(value: string): void {
    this.selector?.abort();
    this.selected = this.choices = undefined;
    this.search = value;
    clearTimeout(this.searchTimer);
    this.searchTimer = window.setTimeout(() => void this.loadChoices(0), 200);
  }
  private get proposed(): Rule | undefined {
    return this.selected
      ? { ...this.selected, kind: this.kind, available: true }
      : undefined;
  }
  private get duplicate(): boolean {
    const proposal = this.proposed;
    return (
      !!proposal &&
      this.rows.some(
        (r, i) => i !== this.editing && r.available && matches(r, proposal)
      )
    );
  }
  private apply(): void {
    if (
      !this.proposed ||
      this.duplicate ||
      this.refreshingChoices ||
      this.choiceError
    )
      return;
    const rules = [...this.rows];
    rules[this.editing < 0 ? rules.length : this.editing] = this.proposed;
    this.closeDialog();
    void this.change(rules);
    void this.focusOn('#draft-title');
  }

  private editor() {
    const available = this.saved!.available;
    const all = defaults.find((r) => r.kind === this.kind);
    const choices = this.choices ?? [];
    const page = this.offset;
    const name = sources[this.kind][1];
    return html`<label
        >Event
        <select
          id="event"
          @change=${(e: Event) => {
            this.kind = (e.target as HTMLSelectElement).value as Kind;
            this.startChoices();
          }}
        >
          ${(Object.keys(sources) as Kind[]).map((k) => html`<option value=${k} ?selected=${k === this.kind} ?disabled=${!available.includes(k)}>${sources[k][0]}${available.includes(k) ? '' : ' · Unavailable'}</option>`)}
        </select>
      </label>
      <p class="meta">${hints[this.kind]}</p>
      ${
        !['merge', 'artifact'].includes(this.kind)
          ? html`<label
              >Search ${name.toLowerCase()}s
              <input
                type="search"
                maxlength="100"
                .value=${this.search}
                @input=${(e: Event) => this.find((e.target as HTMLInputElement).value)}
              />
            </label>`
          : nothing
      }
      ${
        this.choiceError
          ? html`<p role="alert">
              Could not load choices.
              <button @click=${() => this.loadChoices(page)}>Retry</button>
            </p>`
          : html`
              <label
                >${name}
                <select
                  id="choice"
                  ?disabled=${!this.choices}
                  @change=${(e: Event) => {
                    const id = (e.target as HTMLSelectElement).value;
                    this.selected =
                      id === 'all' ? all : choices.find((r) => r.target === id);
                  }}
                >
                  <option value="" disabled ?selected=${!this.selected}>
                    ${this.choices ? 'Choose ' + name.toLowerCase() : 'Loading…'}
                  </option>
                  ${all ? html`<option value="all" ?selected=${this.selected?.target === null}>${all.label}</option>` : nothing}
                  ${this.selected?.target && !choices.some((c) => c.target === this.selected?.target) ? html`<option selected disabled>${this.selected.label}</option>` : nothing}
                  ${choices.map((c) => html`<option value=${c.target} ?selected=${c.target === this.selected?.target}>${c.label}</option>`)}
                </select></label
              >
              <div class="line meta" role="status">
                ${
                  !this.choices
                    ? 'Loading choices…'
                    : !choices.length
                      ? html`No matching choices.
                        ${this.search ? html`<button @click=${() => this.find('')}>Clear search</button>` : 'Check source access or choose another event.'}`
                      : this.total! > pageSize
                        ? html` ${page + 1}–${page + choices.length} of
                            ${this.total}
                            <button
                              ?disabled=${!page}
                              @click=${() => this.loadChoices(page - pageSize)}
                            >
                              Previous
                            </button>
                            <button
                              ?disabled=${page + pageSize >= this.total!}
                              @click=${() => this.loadChoices(page + pageSize)}
                            >
                              Next
                            </button>`
                        : nothing
                }
              </div>
            `
      }
      ${this.proposed ? html`<p>${summary(this.proposed)}</p>` : nothing}
      ${this.duplicate ? html`<p role="alert">This event is already covered. Edit the existing rule or choose another source.</p>` : nothing}`;
  }

  private dialogContent() {
    const save = this.modal === 'save';
    const action = save
      ? 'Confirm save'
      : this.editing < 0
        ? 'Add rule'
        : 'Apply changes';
    return html`<dialog
      aria-labelledby="modal-heading"
      @cancel=${(e: Event) => {
        e.preventDefault();
        if (!this.saving) this.closeDialog();
      }}
    >
      <header>
        <h2 id="modal-heading">
          ${save ? 'Save this definition for everyone?' : this.editing < 0 ? 'Add rule' : 'Edit rule'}
        </h2>
      </header>
      <div class="dialog-body">
        ${
          save
            ? html`
                <p>
                  Home will recalculate delivery for everyone in this account,
                  including past periods. Each person sees only their permitted
                  results.
                </p>
                <p>
                  <strong
                    >Last ${this.range} ·
                    ${this.preview?.saved_total ?? 'Unavailable'} →
                    ${this.result?.headline ?? 'Unavailable'} outputs</strong
                  >
                  in your view.
                </p>
                ${this.rows.map((r) => html`<div>${summary(r)}</div>`)}
                <p>
                  Weekly reports, schedules and source records stay unchanged.
                  Saving runs no tools and sends nothing.
                </p>
              `
            : this.editor()
        }
      </div>
      <footer>
        <button id="cancel" ?disabled=${this.saving} @click=${this.closeDialog}>
          Cancel
        </button>
        <sl-button
          size="small"
          variant="primary"
          ?disabled=${save ? this.saving : !this.proposed || this.duplicate || !this.choices || this.refreshingChoices || this.choiceError}
          @click=${() => (save ? this.change(this.rows, true) : this.apply())}
          >${this.saving ? 'Saving…' : action}</sl-button
        >
      </footer>
    </dialog>`;
  }

  private problem() {
    const conflict = this.error === 'conflict';
    const invalid = this.error === 'invalid';
    const preview = this.error === 'preview';
    const message = conflict
      ? 'Someone changed this definition. Reload to discard your draft and review the current rules.'
      : invalid
        ? 'A source is unavailable or overlaps another rule. Edit or remove it.'
        : this.error === 'unknown'
          ? 'Save could not be verified. Reload to check the account before trying again.'
          : preview
            ? 'Could not preview these rules.'
            : this.saved
              ? 'Refresh failed. Showing the saved copy from ' +
                new Date(this.saved.result.as_of).toLocaleString() +
                '.'
              : 'Could not load delivery.';
    return html`<p id="problem" role="alert" tabindex="-1">
      ${message}
      ${invalid ? nothing : html`<button @click=${() => (preview ? this.change(this.rows) : this.load())}>${preview || this.error === 'read' ? 'Retry' : 'Reload definition'}</button>`}
    </p>`;
  }

  private rules() {
    const saved = this.saved!;
    const frozen =
      this.error === 'conflict' ||
      this.error === 'unknown' ||
      this.error === 'read' ||
      (this.loading && !this.draft);
    return html`<section class="record-panel" aria-labelledby="draft-title">
      <div class="line">
        <h2 id="draft-title" tabindex="-1">
          ${this.draft ? 'Unsaved rules' : 'Current definition'}
        </h2>
        ${saved.can_manage ? html`<button ?disabled=${frozen || this.rows.length >= 24 || !saved.available.length} @click=${() => this.openDialog('edit')}>Add rule</button>` : html`<span class="meta">Read only</span>`}
      </div>
      <p class="meta" role="status">
        ${this.loading && !this.draft ? 'Checking the latest definition…' : 'Count an output when it matches any rule.'}
      </p>
      ${this.rows.map(
        (r, i) =>
          html`<article>
            <sl-icon
              name=${r.kind ? sources[r.kind][2] : 'lock'}
              aria-hidden="true"
            ></sl-icon>
            <div>
              <strong
                >${r.kind ? sources[r.kind][0] : 'Restricted source'}</strong
              >
              <div class="meta">
                ${r.available ? r.label : 'Unavailable in this view'}
              </div>
            </div>
            ${
              saved.can_manage
                ? html`<div class="row-actions">
                    <button
                      aria-label=${'Edit ' + summary(r)}
                      ?disabled=${frozen}
                      @click=${() => this.openDialog('edit', i)}
                    >
                      Edit
                    </button>
                    <button
                      aria-label=${'Remove ' + summary(r)}
                      ?disabled=${frozen}
                      @click=${() => {
                        void this.change(
                          this.rows.filter((_, idx) => idx !== i)
                        );
                        void this.focusOn('#draft-title');
                      }}
                    >
                      Remove
                    </button>
                  </div>`
                : nothing
            }
          </article>`
      )}
      ${!this.rows.length ? html`<p role="status">Add at least one rule or reset to defaults.</p>` : nothing}
      ${this.rows.length === 24 ? html`<p>Remove a rule before adding another. This definition has 24 rules.</p>` : nothing}
      ${
        saved.can_manage
          ? html`<div class="line foot">
              <button
                class="link"
                ?disabled=${frozen || !defaults.every((r) => saved.available.includes(r.kind))}
                @click=${() => this.change(defaults)}
              >
                Reset to defaults
              </button>
              ${
                this.draft
                  ? html`<button
                      @click=${() => {
                        void this.load();
                        void this.focusOn('h1');
                      }}
                    >
                      Cancel changes
                    </button>`
                  : nothing
              }
            </div>`
          : html`<p class="meta foot">
              An account manager with access to the rules can change this
              definition.
            </p>`
      }
      ${
        this.draft
          ? html`<details>
              <summary>Saved definition</summary>
              ${saved.rules.map((r) => html`<p>${summary(r)}</p>`)}
            </details>`
          : nothing
      }
      <details>
        <summary>How delivery is counted</summary>
        <p>
          Each object or event counts once per period, even when rules overlap.
          A session, a file it produced and an approval are separate results.
        </p>
        ${[...new Set(this.rows.map((r) => r.kind))].map((k) => (k ? html`<p>${hints[k]}</p>` : nothing))}
        <p>
          Home splits priced session usage in the period across matching
          sessions and files. Costs without a direct recorded link are unknown.
        </p>
      </details>
    </section>`;
  }

  private sample() {
    const result = this.result;
    const count = result?.headline;
    return html`<section
      class="record-panel"
      aria-labelledby="preview-title"
      aria-busy=${this.loading}
    >
      <div class="line">
        <h2 id="preview-title">Preview</h2>
        <select
          aria-label="Preview period"
          ?disabled=${this.saving || this.error === 'conflict' || this.error === 'unknown'}
          @change=${(e: Event) => {
            this.range = (e.target as HTMLSelectElement).value as BriefingRange;
            if (this.draft) void this.change(this.draft);
            else void this.load();
          }}
        >
          ${BRIEFING_RANGES.map((r) => html`<option value=${r} ?selected=${this.range === r}>${rangeOption(r)}</option>`)}
        </select>
      </div>
      ${
        !result
          ? this.loading
            ? this.skeleton()
            : html`<p role="status">Review your rules to preview delivery.</p>`
          : html`
              <p class="meta">
                Your visible results · Last ${this.range} · UTC
              </p>
              <p class="total" role="status">
                ${count == null ? 'Unavailable' : count.toLocaleString() + (count === 1 ? ' output' : ' outputs')}
              </p>
              ${this.draft ? html`<p>Saved definition · ${this.preview?.saved_total ?? 'Unavailable'}</p>` : nothing}
              ${result.coverage.unavailable ? html`<p>Some sources are unavailable. ${this.saved?.can_manage ? 'Edit or remove unavailable rules.' : 'Ask an account manager to check access.'}</p>` : nothing}
              ${result.coverage.estimated_dates ? html`<p class="meta">Some issue dates are estimated from the first known update while closed.</p>` : nothing}
              ${count === 0 ? html`<p>No matching results. Try a longer period or check which events your account records.</p>` : nothing}
              ${
                count
                  ? html`<p class="meta">
                        ${Object.entries(result.details.counts ?? {})
                          .map(([k, n]) => outputWords(k, n))
                          .join(' · ')}
                      </p>
                      <h2>Recent matches</h2>
                      ${result.items.map(
                        (item) =>
                          html`<div class="sample line">
                            <span>${item.subject} · ${item.action}</span>
                            <time class="meta" datetime=${item.at}
                              >${new Date(item.at).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })}</time
                            >
                          </div>`
                      )}`
                  : nothing
              }
            `
      }
    </section>`;
  }
  private skeleton() {
    return html`<div aria-hidden="true">
      ${[1, 2, 3, 4].map(() => html`<div class="skeleton"></div>`)}
    </div>`;
  }
  render() {
    return html`<div class="page reports records-page">
      <a class="back" href="/console"
        ><sl-icon name="arrow-left" aria-hidden="true"></sl-icon>Home</a
      >
      <div class="heading">
        <div>
          <h1 tabindex="-1">${title}</h1>
          <p class="meta">
            ${this.saved ? `Account definition · ${this.saved.revision ? 'Revision ' + this.saved.revision : 'Defaults'}` : 'Account definition'}
          </p>
        </div>
        ${this.draft ? html`<sl-button variant="primary" size="small" ?disabled=${!this.preview || !this.valid || this.loading || !!this.error} @click=${() => this.openDialog('save')}>Save changes</sl-button>` : nothing}
      </div>
      ${
        this.error === 'denied'
          ? html`<p role="alert">
              Delivery is unavailable in this view. Ask an account manager for
              access.
            </p>`
          : html` ${this.error ? this.problem() : nothing}
            ${this.notice ? html`<p role="status" id="receipt" tabindex="-1">${this.notice} <a href="/console">View Home</a></p>` : nothing}
            ${
              this.saved
                ? html`<div class="record-grid">
                      ${this.rules()}${this.sample()}
                    </div>
                    ${this.saved.result.details.can_view_report ? html`<p class="meta note"><a class="report" href="/console/reports/delivery">Delivery report</a> · Weekly reports and schedules stay unchanged.</p>` : nothing} `
                : this.loading
                  ? html`<div
                      class="record-grid"
                      aria-busy="true"
                      aria-label="Loading delivery"
                    >
                      <div class="record-panel">${this.skeleton()}</div>
                      <div class="record-panel">${this.skeleton()}</div>
                    </div>`
                  : nothing
            }
            ${this.modal ? this.dialogContent() : nothing}`
      }
    </div>`;
  }
}
