import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import {
  announcePlanChange,
  findTargets,
  saveTarget,
  type OutcomeRail,
  type TargetPage,
  type TargetOption,
} from '../console-plan-api';
import { CONSOLE_PAGE_SIZE } from '../console-paging';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';
import { outcomeTitle } from '../utils/plan-catalogue';
import { ConsoleWindowedList, type ConsoleRow } from './console-windowed-list';

/** Keep keyboard selection and focus in the same window as the displayed rows. */
@customElement('plan-target-options')
class TargetOptions extends ConsoleWindowedList<TargetOption> {
  @property() selected = '';
  @property({ type: Boolean }) disabled = false;

  static styles = [
    ...ConsoleWindowedList.styles,
    css`
      :host {
        --console-list-height: min(40dvh, 22rem);
      }
      label {
        display: flex;
        align-items: center;
        gap: var(--sl-spacing-small);
        min-height: 44px;
        cursor: pointer;
        border-bottom: 1px solid var(--console-hairline);
        font-size: var(--console-text-meta);
        overflow-wrap: anywhere;
      }
      label:hover {
        background: var(--console-hover-tint);
      }
    `,
  ];

  private choose(id: string): void {
    this.dispatchEvent(new CustomEvent('target-selected', { detail: id }));
  }

  private async navigate(event: KeyboardEvent, index: number): Promise<void> {
    const length = this.rows.length;
    const next: Record<string, number> = {
      ArrowDown: (index + 1) % length,
      ArrowRight: (index + 1) % length,
      ArrowUp: (index + length - 1) % length,
      ArrowLeft: (index + length - 1) % length,
      Home: 0,
      End: length - 1,
    };
    if (this.disabled || typeof next[event.key] !== 'number') return;
    event.preventDefault();
    const target = next[event.key];
    const id = this.rows[target].id;
    this.choose(id);
    await this.focusRow(target);
    this.renderRoot
      .querySelector<HTMLInputElement>(`[data-id="${CSS.escape(id)}"] input`)
      ?.focus();
  }

  override present = (item: TargetOption, index: number): ConsoleRow => ({
    ...item,
    href: '',
    facts: [],
    content: html`<label
      ><input
        type="radio"
        name="target"
        ?disabled=${this.disabled}
        .checked=${this.selected === item.id}
        @keydown=${(event: KeyboardEvent) => void this.navigate(event, index)}
        @change=${() => this.choose(item.id)}
      />${item.name}</label
    >`,
  });
}

/** A choice of existing evidence. Opening the picker never starts setup. */
@customElement('plan-target')
export class PlanTarget extends LitElement {
  @property({ attribute: false }) rail!: OutcomeRail;
  @property({ type: Boolean }) pickOnly = false;
  @state() private draft?: OutcomeRail;
  @state() private selected = '';
  @state() private result?: TargetPage;
  @state() private loading = false;
  @state() private saving = false;
  @state() private error = '';
  @state() private offset = 0;
  private search = '';
  private timer?: number;
  private request?: AbortController;
  private release?: () => void;

  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: block;
        overflow-wrap: anywhere;
        font-size: var(--console-text-meta);
      }
      .link {
        color: var(--console-link-color);
        background: none;
        border: none;
        font: inherit;
        cursor: pointer;
        padding: var(--sl-spacing-x-small) 0;
      }
      p {
        color: var(--console-meta-color);
        margin: 0 0 var(--sl-spacing-medium);
      }
      input[type='search'] {
        box-sizing: border-box;
        width: 100%;
        padding: var(--sl-spacing-small);
        background: var(--console-surface);
        color: inherit;
        font: inherit;
        border: 1px solid var(--console-hairline);
        border-radius: var(--sl-border-radius-medium);
      }
      .pages {
        display: flex;
        gap: var(--sl-spacing-medium);
        align-items: center;
        min-height: 44px;
      }
      .slot {
        height: 44px;
        border-bottom: 1px solid var(--console-hairline);
        background: var(--console-surface);
      }
      [role='alert'] {
        color: var(--sl-color-danger-600);
        margin-top: var(--sl-spacing-small);
      }
      @media (max-width: 767px) {
        sl-dialog::part(panel) {
          width: 100vw;
          max-width: 100vw;
          height: 100dvh;
          max-height: 100dvh;
          border-radius: 0;
        }
        .link,
        input[type='search'],
        sl-button::part(base) {
          min-height: 44px;
        }
      }
    `,
  ];

  connectedCallback(): void {
    super.connectedCallback();
    this.release = currentConsoleSession()?.cache.onDispose(() => this.close());
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    this.release?.();
    this.close();
  }

  private close(): void {
    if (this.draft && this.isConnected)
      this.renderRoot.querySelector<HTMLButtonElement>('.link')?.focus();
    clearTimeout(this.timer);
    this.request?.abort();
    this.draft = undefined;
    this.search = this.error = this.selected = '';
    this.saving = false;
    this.result = undefined;
  }

  private async open(): Promise<void> {
    this.draft = this.rail;
    this.selected = this.rail.target?.id ?? '';
    void this.load(0);
    // A dialog rendered already open emits no initial-focus event: move
    // focus to the search field ourselves once the dialog exists.
    await this.updateComplete;
    const dialog = this.renderRoot.querySelector('sl-dialog');
    await (dialog as (Element & { updateComplete?: Promise<unknown> }) | null)
      ?.updateComplete;
    if (this.draft)
      this.renderRoot
        .querySelector<HTMLInputElement>('input[type="search"]')
        ?.focus();
  }

  private filter(event: Event): void {
    this.search = (event.target as HTMLInputElement).value;
    clearTimeout(this.timer);
    this.request?.abort();
    this.selected = '';
    this.result = undefined;
    this.loading = true;
    this.timer = window.setTimeout(() => void this.load(0), 200);
  }

  private async load(offset: number): Promise<void> {
    this.request?.abort();
    const controller = (this.request = new AbortController());
    const { signal } = controller;
    const cache = currentConsoleSession()?.cache;
    const outcome = this.rail.outcome;
    const q = this.search;
    this.loading = true;
    this.error = '';
    if (offset !== this.offset) this.result = undefined;
    this.offset = offset;
    const fetch = (inner: AbortSignal): Promise<TargetPage> =>
      findTargets(outcome, q, offset, inner);
    const read = cache?.read<TargetPage>(
      { resource: 'console.plan.targets', filters: { outcome, q, offset } },
      fetch,
      signal
    );
    this.result = read?.hit?.value;
    try {
      const result = await (read?.refresh ?? fetch(signal));
      if (signal.aborted) return;
      this.result = result;
    } catch {
      if (!signal.aborted) {
        this.result = undefined;
        this.error = 'Could not load choices.';
      }
    } finally {
      if (!signal.aborted) this.loading = false;
    }
  }

  private async save(): Promise<void> {
    const draft = this.draft;
    if (!draft || this.saving || this.loading || !this.selected) return;
    if (this.pickOnly) {
      const option = this.result?.items.find(
        (item) => item.id === this.selected
      );
      if (option)
        this.dispatchEvent(
          new CustomEvent('target-picked', { detail: option })
        );
      this.close();
      return;
    }
    const cache = currentConsoleSession()?.cache;
    const { signal } = (this.request = new AbortController());
    this.saving = true;
    try {
      await saveTarget(draft, this.selected, signal);
      if (signal.aborted) return;
      this.close();
      announcePlanChange(cache);
    } catch (error) {
      if (signal.aborted) return;
      const status = (error as { status?: number }).status;
      this.saving = false;
      if ([403, 409, 422].includes(status ?? 0)) {
        this.error =
          status === 409
            ? 'Your plan changed. Close and review it again.'
            : 'This choice is no longer available. Review your plan.';
        this.selected = '';
        this.result = undefined;
        announcePlanChange(cache);
      } else this.error = 'Could not save your choice. Try again.';
    }
  }

  render() {
    const target = this.rail?.target;
    if (!target) return nothing;
    const result = this.result;
    const label = target.label.toLowerCase();
    const stale = this.draft && this.draft.target?.revision !== target.revision;
    if (target.only && !this.pickOnly)
      return html`${target.label} · ${target.name}`;
    return html`${target.name ? html`${target.label} · ${target.name} · ` : nothing}
      <button class="link" @click=${this.open}>
        ${target.name ? 'Change' : 'Choose'} ${label}
      </button>
      ${
        this.draft
          ? html`<sl-dialog
              open
              label=${'Choose ' + label}
              @sl-request-close=${(event: Event) => (this.saving ? event.preventDefault() : this.close())}
              @sl-initial-focus=${(event: Event) => {
                event.preventDefault();
                this.renderRoot.querySelector('input')?.focus();
              }}
            >
              <p>
                ${outcomeTitle(this.rail.outcome)}.
                ${this.pickOnly ? 'Select the server to configure.' : 'Your plan will check this ' + label + ' for progress.'}
                No access or settings change.
              </p>
              <input
                type="search"
                aria-label=${'Find ' + label}
                placeholder=${'Find ' + label}
                maxlength="200"
                ?disabled=${this.saving || stale}
                @input=${this.filter}
              />
              ${
                this.loading && !result
                  ? html`<div aria-busy="true">
                      <div class="slot"></div>
                      <div class="slot"></div>
                    </div>`
                  : nothing
              }
              ${
                result
                  ? html`<div class="pages" role="status">
                        ${result.items.length ? `${this.offset + 1}–${this.offset + result.items.length} of ${result.total}` : 'No matches.'}
                        ${
                          this.offset
                            ? html`<button
                                class="link"
                                ?disabled=${this.saving}
                                @click=${() => {
                                  this.selected = '';
                                  void this.load(
                                    this.offset - CONSOLE_PAGE_SIZE
                                  );
                                }}
                              >
                                Previous
                              </button>`
                            : nothing
                        }
                        ${
                          this.offset + CONSOLE_PAGE_SIZE < result.total
                            ? html`<button
                                class="link"
                                ?disabled=${this.saving}
                                @click=${() => {
                                  this.selected = '';
                                  void this.load(
                                    this.offset + CONSOLE_PAGE_SIZE
                                  );
                                }}
                              >
                                Next
                              </button>`
                            : nothing
                        }
                      </div>
                      <plan-target-options
                        embedded
                        compact
                        .label=${target.label}
                        .rows=${result.items}
                        .count=${{ matched: result.total, total: result.total }}
                        .selected=${this.selected}
                        ?disabled=${this.saving || stale}
                        @target-selected=${(event: CustomEvent<string>) => (this.selected = event.detail)}
                      ></plan-target-options>`
                  : nothing
              }
              ${
                this.error || stale
                  ? html`<div role="alert">
                      ${this.error || 'Your plan changed. Close and review it again.'}
                      ${this.error === 'Could not load choices.' ? html`<button class="link" @click=${() => void this.load(this.offset)}>Retry</button>` : nothing}
                    </div>`
                  : nothing
              }
              <sl-button
                slot="footer"
                ?disabled=${this.saving}
                @click=${this.close}
                >Cancel</sl-button
              >
              <sl-button
                slot="footer"
                variant="primary"
                ?loading=${this.saving}
                ?disabled=${this.loading || stale || !result?.items.some((item) => item.id === this.selected) || this.selected === target.id}
                @click=${this.save}
                >${this.pickOnly ? 'Continue' : 'Save choice'}</sl-button
              >
            </sl-dialog>`
          : nothing
      }`;
  }
}
