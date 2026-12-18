import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement, property, query, state } from 'lit/decorators.js';
import { repeat } from 'lit/directives/repeat.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import { Router, warmDestination } from '../router';
import { revealEntry, setShowEverything } from '../utils/console-preferences';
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
  @property({ type: Boolean }) showAll = false;
  @property({ attribute: false }) start: string | null = null;
  @property({ attribute: false }) pin = revealEntry;
  @property({ attribute: false }) toggle = setShowEverything;

  @query('dialog') private dialog!: HTMLDialogElement;
  @state() private pending = false;
  @state() private refused: Revealable | boolean | null = null;

  static styles = css`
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
    dialog::backdrop {
      background: color-mix(in srgb, var(--console-page) 65%, transparent);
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
      dialog {
        inset: max(6px, env(safe-area-inset-top)) 6px auto;
        width: auto;
        max-width: none;
        max-height: calc(
          100dvh - 12px - env(safe-area-inset-top) - env(safe-area-inset-bottom)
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
  `;

  protected firstUpdated(): void {
    this.dialog.showModal();
  }

  private close(): void {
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
          <div class="row">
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
                >${entry.label}<span class="purpose"
                  >${purposes[entry.id]}</span
                ></span
              >
            </button>
            <button
              type="button"
              title="Pin ${entry.label}"
              aria-label="Pin ${entry.label}"
              aria-disabled=${this.pending}
              @click=${() => this.save(entry.id)}
            >
              <sl-icon name="plus-lg" aria-hidden="true"></sl-icon>
            </button>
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
      </div>
    </dialog>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'navigation-more': NavigationMore;
  }
}
