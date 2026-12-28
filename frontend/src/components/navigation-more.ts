import { consoleDialogMotion } from '../console-transition';
import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { Router, warmDestination } from '../router';
import {
  moveToMore,
  revealEntry,
  setShowEverything,
} from '../utils/console-preferences';
import type { Revealable, Sidebar } from './navigation-growth';

const purposes: Record<Revealable, string> = {
  agents: 'Whatever acts through Preloop, with its connections and extensions.',
  people: 'Members, teams, roles and what each may reach.',
  devices: 'Machines that run agents, and which are covered.',
  tools: 'MCP servers, tool sets and native tools.',
  models: 'Models and providers agents may call.',
  rules: 'What is allowed, held for approval or denied, and who is asked.',
  flows: 'Agents that run on an event, with their trackers and runners.',
  runs: 'Every flow run, grouped by flow, outcome or cause.',
  sessions: 'Every agent session, live and past.',
  spend: 'What it cost, budgets and gateway traffic.',
  reports: 'Delivery, weekly review and compliance.',
};

/** Dormant places share the sidebar's order. Opening one is not a pin. */
@customElement('navigation-more')
export class NavigationMore extends LitElement {
  @property({ attribute: false }) entries: Sidebar['dormant'] = [];
  /** Shown entries a person may move to More, in sidebar order. */
  @property({ attribute: false }) shown: Sidebar['dormant'] = [];
  /** The current page's entry when it is under More. */
  @property({ attribute: false }) here: Revealable | null = null;
  /** Acting as someone else: the sidebar cannot be changed. */
  @property({ type: Boolean }) impersonating = false;
  @property({ type: Boolean }) showAll = false;
  /** The button that opened the menu, which stands beside it. */
  @property({ attribute: false }) anchor: HTMLElement | null = null;
  @property({ attribute: false }) start: string | null = null;
  @property({ attribute: false }) pin = revealEntry;
  @property({ attribute: false }) move = moveToMore;
  @property({ attribute: false }) toggle = setShowEverything;

  @query('dialog') private dialog!: HTMLDialogElement;
  @state() private pending = false;
  @state() private refused: Revealable | boolean | null = null;
  /**
   * Rows of Edit sidebar, fixed when it opens so nothing reorders or
   * disappears under the pointer; null shows the menu.
   */
  @state() private editing: Sidebar['dormant'] | null = null;
  /** Entries moved in this Edit sidebar, offered Undo until the menu closes. */
  @state() private moved: ReadonlySet<Revealable> = new Set();

  static styles = [
    consoleDialogMotion,
    css`
      dialog {
        position: fixed;
        box-sizing: border-box;
        inset: auto auto 30px 215px;
        margin: 0;
        width: 350px;
        max-height: calc(100dvh - 60px);
        padding: 6px;
        background: var(--console-surface-raised);
        color: var(--console-body-color);
        font: inherit;
        line-height: 1.4;
        border: none;
        border-radius: 8px;
        box-shadow: var(--console-raised-shadow);
        overscroll-behavior: contain;
      }
      /* A menu, not a page: what is behind it stays readable. */
      dialog::backdrop {
        background: transparent;
      }
      header,
      .row,
      button,
      .error {
        display: flex;
        align-items: center;
        gap: 10px;
      }
      header {
        justify-content: space-between;
        padding: 0 4px 6px 10px;
        font-weight: 600;
      }
      button {
        font: inherit;
        color: inherit;
        background: none;
        border: none;
        border-radius: 4px;
        text-align: left;
        cursor: pointer;
        min-height: var(--frame-hit, 32px);
        min-width: var(--frame-hit, 32px);
        justify-content: center;
        padding: 0;
      }
      button:hover {
        background: var(--console-hover-tint);
      }
      button:focus-visible {
        outline: 2px solid var(--console-link-color);
        outline-offset: -2px;
      }
      .destination,
      .command {
        width: 100%;
        padding: 8px 10px;
        justify-content: flex-start;
      }
      .destination {
        flex: 1;
        min-width: 0;
      }
      sl-icon {
        flex: none;
        font-size: 18px;
      }
      .purpose {
        display: block;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color);
      }
      .commands {
        border-top: 1px solid var(--console-hairline);
      }
      .error {
        padding: 6px 10px;
      }
      .error button {
        color: var(--console-link-color);
      }
      .back {
        display: none;
      }
      .here {
        margin-left: 8px;
        padding: 1px 8px;
        border-radius: 10px;
        background: var(--console-selected-tint);
        color: var(--console-link-color);
        font-size: var(--console-text-meta, 13px);
        font-weight: 400;
      }
      .row.current {
        background: var(--console-selected-tint);
        border-radius: 6px;
      }
      .edit-head {
        justify-content: flex-start;
        gap: 4px;
        padding: 0 4px 6px 0;
      }
      .edit-head .back-edit {
        color: var(--console-link-color);
      }
      .edit-row {
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 4px 4px 4px 10px;
        border-top: 1px solid var(--console-hairline);
      }
      .edit-row:first-of-type {
        border-top: none;
      }
      .edit-row .name {
        flex: 1;
        min-width: 0;
        font-weight: 600;
      }
      .edit-row .move {
        padding: 4px 10px;
        border: 1px solid var(--console-hairline);
        font-size: var(--console-text-meta, 13px);
      }
      .edit-row .done {
        color: var(--console-meta-color);
        font-size: var(--console-text-meta, 13px);
      }
      .edit-row .undo {
        padding: 0 8px;
        color: var(--console-link-color);
        font-size: var(--console-text-meta, 13px);
      }
      .note {
        margin: 8px 10px 4px;
        font-size: var(--console-text-meta, 13px);
        color: var(--console-meta-color);
      }
      @media (max-width: 1199px) {
        dialog {
          left: 64px;
        }
      }
      @media (max-width: 767px), (pointer: coarse) {
        button {
          min-width: 44px;
          min-height: 44px;
        }
      }
      @media (max-width: 767px) {
        dialog::backdrop {
          background: color-mix(in srgb, var(--console-page) 65%, transparent);
        }
        dialog {
          inset: max(6px, env(safe-area-inset-top)) 6px auto;
          width: auto;
          max-width: none;
          max-height: calc(
            100dvh -
              12px - env(safe-area-inset-top) - env(safe-area-inset-bottom)
          );
        }
        .back {
          display: flex;
        }
        .close {
          display: none;
        }
        .row {
          align-items: flex-start;
        }
      }
    `,
  ];

  protected firstUpdated(): void {
    this.dialog.showModal();
  }

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('resize', this.place);
  }

  disconnectedCallback(): void {
    super.disconnectedCallback();
    window.removeEventListener('resize', this.place);
  }

  // Editing the sidebar changes the height, so the place is taken again.
  protected updated(): void {
    this.place();
  }

  /**
   * Beside the More button: tops level, or as low as the window allows. The
   * sidebar stays uncovered, with Emergency stop in it. A phone keeps the
   * sheet at the top of the screen.
   */
  private place = (): void => {
    const { style } = this.dialog;
    style.inset = '';
    const box = this.anchor?.getBoundingClientRect();
    if (!box?.width || window.matchMedia('(max-width: 767px)').matches) return;
    const edge = 8;
    const top = Math.min(
      box.top,
      window.innerHeight - this.dialog.offsetHeight - edge
    );
    style.inset = `${Math.max(edge, top)}px auto auto ${box.right + edge}px`;
  };

  private close(): void {
    this.editing = null;
    this.moved = new Set();
    this.dialog.close();
    this.dispatchEvent(new CustomEvent('more-close'));
  }

  private openPage(href: string): void {
    this.close();
    Router.go(href);
  }

  private keydown(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      event.stopPropagation();
      event.preventDefault();
      this.close();
      return;
    }
    const keys = [
      'ArrowUp',
      'ArrowDown',
      'ArrowLeft',
      'ArrowRight',
      'Home',
      'End',
    ];
    if (!keys.includes(event.key)) return;
    const buttons = Array.from(this.dialog.querySelectorAll('button')).filter(
      (b) => b.getClientRects().length
    );
    const index = buttons.indexOf(event.target as HTMLButtonElement);
    const step = event.key === 'ArrowUp' || event.key === 'ArrowLeft' ? -1 : 1;
    const target =
      event.key === 'Home'
        ? 0
        : event.key === 'End'
          ? buttons.length - 1
          : (index + step + buttons.length) % buttons.length;
    event.preventDefault();
    buttons[target]?.focus();
  }

  private async save(choice: Revealable | boolean): Promise<void> {
    if (this.pending) return;
    this.pending = true;
    this.refused = null;
    try {
      if (typeof choice === 'boolean') {
        await this.toggle(choice);
        if (this.isConnected) this.close();
      } else {
        const index = this.entries.findIndex((entry) => entry.id === choice);
        if (index < 0) return;
        // Move before the optimistic write removes the focused row.
        this.dialog
          .querySelectorAll<HTMLButtonElement>('.destination, .command')
          [index + 1]?.focus();
        if (!(await this.pin(choice))) this.refused = choice;
      }
    } catch {
      this.refused = choice;
    } finally {
      this.pending = false;
      if (this.refused !== null) {
        await this.updateComplete;
        this.dialog.querySelector<HTMLButtonElement>('.error button')?.focus();
      }
    }
  }

  private async openEdit(): Promise<void> {
    this.editing = [...this.shown];
    this.moved = new Set();
    this.refused = null;
    await this.updateComplete;
    this.dialog.querySelector<HTMLButtonElement>('.edit-row button')?.focus();
  }

  private async closeEdit(): Promise<void> {
    this.editing = null;
    this.refused = null;
    await this.updateComplete;
    this.dialog.querySelector<HTMLButtonElement>('.edit-sidebar')?.focus();
  }

  /** Move one entry to More, or undo; the row changes in place. */
  private async moveEntry(id: Revealable, hide: boolean): Promise<void> {
    if (this.pending) return;
    this.pending = true;
    this.refused = null;
    try {
      if (!(await this.move(id, hide))) this.refused = id;
      else {
        const next = new Set(this.moved);
        if (hide) next.add(id);
        else next.delete(id);
        this.moved = next;
      }
    } catch {
      this.refused = id;
    } finally {
      this.pending = false;
      await this.updateComplete;
      this.dialog
        .querySelector<HTMLButtonElement>(
          `.edit-row[data-entry="${id}"] button`
        )
        ?.focus();
    }
  }

  private renderEdit(rows: Sidebar['dormant']): TemplateResult {
    return html`<header class="edit-head">
        <button
          type="button"
          class="back-edit"
          aria-label="Back to More"
          @click=${this.closeEdit}
        >
          <sl-icon name="chevron-left" aria-hidden="true"></sl-icon>
        </button>
        <span id="more-title">Edit sidebar</span>
      </header>
      ${repeat(
        rows,
        (entry) => entry.id,
        (entry) => {
          const moved = this.moved.has(entry.id);
          return html`<div class="edit-row" data-entry=${entry.id}>
              <sl-icon name=${entry.icon} aria-hidden="true"></sl-icon>
              <span class="name">${entry.label}</span>
              ${
                moved
                  ? html`<span class="done">Moved to More</span>
                      <button
                        type="button"
                        class="undo"
                        aria-label="Undo moving ${entry.label} to More"
                        aria-disabled=${this.pending}
                        @click=${() => this.moveEntry(entry.id, false)}
                      >
                        Undo
                      </button>`
                  : html`<button
                      type="button"
                      class="move"
                      aria-label="Move ${entry.label} to More"
                      aria-disabled=${this.pending}
                      @click=${() => this.moveEntry(entry.id, true)}
                    >
                      Move to More
                    </button>`
              }
            </div>
            ${
              this.refused === entry.id
                ? html`<div class="error" role="alert">
                    Could not save your sidebar.
                    <button
                      type="button"
                      @click=${() => this.moveEntry(entry.id, !moved)}
                    >
                      Retry
                    </button>
                  </div>`
                : nothing
            }`;
        }
      )}
      <p class="note">
        Home, Inbox and Audit log always stay. Moved entries are under More and
        in Find or ask.
      </p>`;
  }

  private error(choice: Revealable | boolean): TemplateResult | typeof nothing {
    if (this.refused !== choice) return nothing;
    return html`<div class="error" role="alert">
      ${typeof choice === 'boolean' ? 'Could not save your sidebar.' : 'Could not save the pin.'}
      <button type="button" @click=${() => this.save(choice)}>Retry</button>
    </div>`;
  }

  protected render(): TemplateResult {
    return html`<dialog
      aria-labelledby="more-title"
      @keydown=${this.keydown}
      @cancel=${this.close}
      @click=${(event: MouseEvent) => {
        if (event.target !== this.dialog) return;
        const box = this.dialog.getBoundingClientRect();
        if (
          event.clientX < box.left ||
          event.clientX > box.right ||
          event.clientY < box.top ||
          event.clientY > box.bottom
        )
          this.close();
      }}
    >
      ${this.editing ? this.renderEdit(this.editing) : this.renderMenu()}
    </dialog>`;
  }

  private renderMenu(): TemplateResult {
    const locked = this.impersonating;
    return html`
      <header>
        <span id="more-title">More</span>
        <button type="button" class="back" @click=${this.close}>Back</button>
        <button
          type="button"
          class="close"
          aria-label="Close"
          @click=${this.close}
        >
          <sl-icon name="x-lg" aria-hidden="true"></sl-icon>
        </button>
      </header>
      ${repeat(
        this.entries,
        (entry) => entry.id,
        (entry) => html`
          <div class="row ${entry.id === this.here ? 'current' : ''}">
            <button
              type="button"
              class="destination"
              data-entry=${entry.id}
              @pointerenter=${() => warmDestination(entry.href)}
              @focus=${() => warmDestination(entry.href)}
              @click=${() => this.openPage(entry.href)}
            >
              <sl-icon name=${entry.icon} aria-hidden="true"></sl-icon>
              <span
                >${entry.label}${
                  entry.id === this.here
                    ? html`<span class="here">You are here</span>`
                    : nothing
                }<span class="purpose">${purposes[entry.id]}</span></span
              >
            </button>
            ${
              locked
                ? nothing
                : html`<button
                    type="button"
                    title="Pin ${entry.label}"
                    aria-label="Pin ${entry.label}"
                    aria-disabled=${this.pending}
                    @click=${() => this.save(entry.id)}
                  >
                    <sl-icon name="plus-lg" aria-hidden="true"></sl-icon>
                  </button>`
            }
          </div>
          ${this.error(entry.id)}
        `
      )}
      <div class=${this.entries.length ? 'commands' : ''}>
        ${
          this.start
            ? html`<button
                type="button"
                class="command"
                @pointerenter=${() => warmDestination(this.start!)}
                @focus=${() => warmDestination(this.start!)}
                @click=${() => this.openPage(this.start!)}
              >
                <sl-icon name="grid" aria-hidden="true"></sl-icon>
                <span
                  >Start something new<span class="purpose"
                    >Choose another outcome.</span
                  ></span
                >
              </button>`
            : nothing
        }
        ${
          locked || this.showAll || !this.shown.length
            ? nothing
            : html`<button
                type="button"
                class="command edit-sidebar"
                @click=${this.openEdit}
              >
                <sl-icon name="sliders" aria-hidden="true"></sl-icon>
                Edit sidebar
              </button>`
        }
        <button
          type="button"
          class="command"
          aria-disabled=${this.pending}
          @click=${() => this.save(!this.showAll)}
        >
          <sl-icon name="list" aria-hidden="true"></sl-icon>
          ${this.showAll ? 'Use my sidebar' : 'Show everything'}
        </button>
        ${this.error(!this.showAll)}
        ${
          locked
            ? html`<p class="note">
                You cannot change this sidebar while acting as someone else.
              </p>`
            : nothing
        }
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'navigation-more': NavigationMore;
  }
}
