import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';

import '@shoelace-style/shoelace/dist/components/alert/alert.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/dialog/dialog.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import '@shoelace-style/shoelace/dist/components/checkbox/checkbox.js';
import { consoleDialogStyles } from '../styles/console-dialog';
import { deliberatePressesOnly } from '../utils/deliberate-press';

export interface ConfirmDialogOptions {
  title: string;
  message: string;
  /** Extra muted line under the message, for consequences worth spelling out. */
  detail?: string;
  content?: HTMLElement;
  reason?: { required: boolean; value: string };
  validate?: () => boolean;
  /** Nested shadow DOM hides the actual trigger from document.activeElement. */
  returnFocusOnCancel?: HTMLElement;
  /** Drop a scoped question when its page or signed-in identity goes away. */
  signal?: AbortSignal;
  /** Use the new console's narrow sheet and touch targets. */
  consoleForm?: boolean;
  confirmLabel?: string;
  cancelLabel?: string;
  rememberKey?: string;
  variant?: 'danger' | 'primary';
  /** Another way out of the question. It closes the dialog unconfirmed. */
  alternative?: { label: string; onChoose: () => void };
}

/**
 * The console's replacement for `window.confirm`.
 *
 * A native confirm cannot be styled, cannot be themed for dark mode, blocks the
 * whole tab and reads as a browser warning rather than as part of the product.
 * One singleton `sl-dialog` lives at the end of `document.body` and every call
 * site awaits a promise instead.
 */
@customElement('confirm-dialog')
export class ConfirmDialog extends LitElement {
  @state() private options: ConfirmDialogOptions | null = null;
  @state() private remember = false;
  @state() private isOpen = false;

  constructor() {
    super();
    // The press that opened the dialog is no answer to it.
    deliberatePressesOnly(this);
  }

  private returnFocusOnCancel?: HTMLElement;
  private readonly remembered = new Set<string>();
  private readonly clearRemembered = () => {
    this.remembered.clear();
    if (this.options?.rememberKey && this.isOpen) this.cancel();
  };

  connectedCallback(): void {
    super.connectedCallback();
    window.addEventListener('auth-change', this.clearRemembered);
  }

  disconnectedCallback(): void {
    window.removeEventListener('auth-change', this.clearRemembered);
    this.clearRemembered();
    super.disconnectedCallback();
  }

  private resolver: ((confirmed: boolean) => void) | null = null;
  /**
   * Set while the confirm button settles the promise, so the `sl-after-hide`
   * that Shoelace fires on the way out is not read as a cancel.
   */
  private settled = false;

  static styles = [
    consoleDialogStyles,
    css`
      /*
       * Not \`display: contents\`: Playwright's accessibility snapshot (and
       * some screen readers) drop a shadow host laid out that way, taking
       * the whole dialog with it. The panel is position: fixed, so a block
       * host takes no space.
       */
      :host {
        display: block;
      }
      sl-dialog[data-console-form] {
        --sl-input-height-medium: 32px;
        overflow-wrap: anywhere;
      }
      sl-dialog[data-console-form] .message,
      sl-dialog[data-console-form] .detail {
        line-height: 1.5;
      }
      @media (max-width: 767px), (pointer: coarse) {
        sl-dialog[data-console-form] {
          --sl-input-height-medium: 44px;
        }
        sl-dialog[data-console-form] sl-button::part(base),
        sl-dialog[data-console-form]::part(close-button__base) {
          min-height: 44px;
          min-width: 44px;
          align-items: center;
        }
      }
      textarea {
        display: block;
        width: 100%;
        box-sizing: border-box;
        padding: 8px;
        margin-top: 6px;
        font: inherit;
        color: inherit;
        background: var(--sl-input-background-color);
        border: 1px solid var(--sl-input-border-color);
        border-radius: var(--sl-border-radius-medium);
      }
      sl-dialog[data-console-form] sl-button[slot='footer']::part(label) {
        white-space: normal;
        overflow-wrap: anywhere;
        line-height: 1.4;
      }
      sl-dialog[data-console-form] sl-button[slot='footer']::part(base) {
        align-items: center;
        height: auto;
      }
      [data-inbox-review] details[data-item] {
        border-top: 1px solid var(--console-hairline);
        padding-block: var(--sl-spacing-x-small);
        line-height: 1.5;
      }
      [data-inbox-review] details[data-item] small {
        display: block;
        margin-inline-start: 1.1em;
        color: var(--console-meta-color);
      }
      [data-inbox-review] summary {
        cursor: pointer;
      }
      .message {
        color: var(--sl-color-neutral-800);
        white-space: pre-line;
      }
      [data-inbox-review] {
        overflow-wrap: anywhere;
      }
      @media (max-width: 767px), (pointer: coarse) {
        [data-inbox-review] ~ sl-button {
          --sl-input-height-medium: 44px;
        }
        sl-dialog:has(> [data-inbox-review])::part(close-button__base) {
          min-height: 44px;
          min-width: 44px;
          justify-content: center;
        }
      }
      .detail {
        margin-top: var(--sl-spacing-small);
        color: var(--sl-color-neutral-600);
        font-size: var(--sl-font-size-small);
        white-space: pre-line;
      }
    `,
  ];

  /** Opens the dialog and resolves once the operator answers. */
  ask(options: ConfirmDialogOptions): Promise<boolean> {
    if (options.signal?.aborted) return Promise.resolve(false);
    if (options.rememberKey && this.remembered.has(options.rememberKey))
      return Promise.resolve(true);
    this.remember = false;
    // A second ask while one is pending cancels the first rather than
    // stranding its caller in a promise that never settles.
    this.settle(false);
    const { returnFocusOnCancel, signal, ...question } = options;
    this.returnFocusOnCancel = returnFocusOnCancel;
    this.options = question;
    this.settled = false;
    const promise = new Promise<boolean>((resolve) => {
      this.resolver = resolve;
    });
    if (this.renderRoot.querySelector('sl-dialog')) {
      this.isOpen = true;
    } else {
      // Shoelace only runs its open sequence (initial focus, focus trap
      // target) when \`open\` changes after the first render; a dialog that is
      // born open never moves focus. Render it closed once, then open it.
      const resolver = this.resolver;
      void this.updateComplete.then(() => {
        if (this.resolver === resolver && !this.settled) this.isOpen = true;
      });
    }
    if (signal) {
      const abort = () => {
        if (this.options !== question) return;
        this.cancel();
        this.options = null;
        this.returnFocusOnCancel = undefined;
      };
      signal.addEventListener('abort', abort, { once: true });
      void promise.then(() => signal.removeEventListener('abort', abort));
    }
    return promise;
  }

  private settle(confirmed: boolean): void {
    const resolver = this.resolver;
    this.resolver = null;
    resolver?.(confirmed);
  }

  private confirm(): void {
    const reason = this.options?.reason;
    if (reason) {
      const field =
        this.renderRoot.querySelector<HTMLTextAreaElement>('[data-reason]')!;
      reason.value = field.value.trim();
      field.setCustomValidity(
        reason.required && !reason.value ? 'Give a reason before deciding.' : ''
      );
      if (!field.reportValidity()) return;
    }
    if (this.options?.validate && !this.options.validate()) return;
    this.returnFocusOnCancel = undefined;
    if (this.remember && this.options?.rememberKey)
      this.remembered.add(this.options.rememberKey);
    this.settled = true;
    this.isOpen = false;
    this.settle(true);
  }

  /**
   * Shoelace renders its own \`role="dialog"\` panel inside its shadow root,
   * where the slotted message and footer buttons are not its DOM
   * descendants and no id in this root can be referenced. The role moves to
   * the \`sl-dialog\` host instead (see \`render\`), so the title, message and
   * buttons all resolve within this shadow root; the panel is demoted so
   * the tree has one dialog node, not two nested ones.
   */
  protected updated(): void {
    const dialog = this.renderRoot.querySelector('sl-dialog') as
      (HTMLElement & { updateComplete?: Promise<unknown> }) | null;
    void dialog?.updateComplete?.then(() => {
      const panel = dialog.shadowRoot?.querySelector('[part~="panel"]');
      if (!panel || panel.getAttribute('role') === 'none') return;
      panel.setAttribute('role', 'none');
      panel.removeAttribute('aria-modal');
      panel.removeAttribute('aria-labelledby');
      panel.removeAttribute('aria-label');
    });
  }

  /** Focus the reason when requested, otherwise start on Cancel. */
  private focusInitial(event: Event): void {
    if (event.target !== event.currentTarget) return;
    const cancel = this.renderRoot.querySelector(
      this.options?.reason ? '[data-reason]' : 'sl-button.cancel'
    ) as HTMLElement | null;
    if (!cancel) return;
    event.preventDefault();
    cancel.focus({ preventScroll: true });
  }

  private cancel(): void {
    this.settled = true;
    this.isOpen = false;
    this.settle(false);
  }

  render() {
    const options = this.options;
    if (!options) return nothing;
    const variant = options.variant || 'primary';
    return html`
      <sl-dialog
        ?data-console-form=${options.consoleForm}
        label=${options.title}
        role=${this.isOpen ? (variant === 'danger' ? 'alertdialog' : 'dialog') : nothing}
        aria-modal=${this.isOpen ? 'true' : nothing}
        aria-labelledby=${this.isOpen ? 'confirm-dialog-title' : nothing}
        aria-describedby=${
          this.isOpen
            ? options.detail
              ? 'confirm-dialog-message confirm-dialog-detail'
              : 'confirm-dialog-message'
            : nothing
        }
        ?open=${this.isOpen}
        @sl-initial-focus=${(event: Event) => this.focusInitial(event)}
        @sl-after-hide=${(event: Event) => {
          if (event.target !== event.currentTarget) return;
          this.isOpen = false;
          // Dismissed with Escape, the overlay or the close button.
          if (!this.settled) this.settle(false);
          const trigger = this.returnFocusOnCancel;
          this.returnFocusOnCancel = undefined;
          if (trigger?.isConnected) trigger.focus({ preventScroll: true });
          if (
            (options.consoleForm || options.reason) &&
            this.options === options
          )
            this.options = null;
        }}
      >
        <span slot="label" id="confirm-dialog-title">${options.title}</span>
        <div class="message" id="confirm-dialog-message">
          ${options.message}
        </div>
        ${
          options.detail
            ? html`<div class="detail" id="confirm-dialog-detail">
                ${options.detail}
              </div>`
            : nothing
        }
        ${options.content ?? nothing}
        ${
          options.reason
            ? html`<label
                >Reason (${options.reason.required ? 'required' : 'optional'})
                <textarea
                  data-reason
                  rows="2"
                  maxlength="2000"
                  .value=${options.reason.value}
                  ?required=${options.reason.required}
                  @input=${(event: Event) => (event.target as HTMLTextAreaElement).setCustomValidity('')}
                  @keydown=${(event: KeyboardEvent) => {
                    if (
                      event.key !== 'Enter' ||
                      event.shiftKey ||
                      event.isComposing ||
                      event.ctrlKey ||
                      event.metaKey ||
                      event.altKey
                    )
                      return;
                    event.preventDefault();
                    if (!event.repeat) this.confirm();
                  }}
                ></textarea>
              </label>`
            : nothing
        }
        ${
          options.rememberKey
            ? html`<sl-checkbox
                ?checked=${this.remember}
                @sl-change=${(event: Event) => {
                  this.remember = (event.target as HTMLInputElement).checked;
                }}
                >Skip this confirmation until I reload or sign out</sl-checkbox
              >`
            : nothing
        }
        <sl-button slot="footer" class="cancel" @click=${() => this.cancel()}>
          ${options.cancelLabel || 'Cancel'}
        </sl-button>
        ${
          options.alternative
            ? html`<sl-button
                slot="footer"
                data-testid="confirm-dialog-alternative"
                @click=${() => {
                  // Before the cancel, which resolves the question.
                  options.alternative!.onChoose();
                  this.cancel();
                }}
                >${options.alternative.label}</sl-button
              >`
            : nothing
        }
        <sl-button
          slot="footer"
          variant=${variant}
          ?outline=${variant === 'danger'}
          data-testid="confirm-dialog-confirm"
          @click=${() => this.confirm()}
        >
          ${options.confirmLabel || 'Confirm'}
        </sl-button>
      </sl-dialog>
    `;
  }
}

let singleton: ConfirmDialog | null = null;

function getConfirmDialog(): ConfirmDialog {
  if (singleton?.isConnected) return singleton;
  singleton = document.createElement('confirm-dialog') as ConfirmDialog;
  document.body.append(singleton);
  return singleton;
}

/**
 * Asks the operator to confirm an action. Resolves `true` only when they press
 * the confirm button; dismissing the dialog any other way resolves `false`.
 */
export function confirmDialog(options: ConfirmDialogOptions): Promise<boolean> {
  return getConfirmDialog().ask(options);
}

/** Return null on cancellation. An empty optional reason confirms the decision. */
export async function confirmWithReason(
  options: ConfirmDialogOptions,
  required = false,
  initial = ''
): Promise<string | null> {
  const reason = { required, value: initial };
  return (await confirmDialog({ ...options, reason })) ? reason.value : null;
}

/** Test seam: drops the singleton so each case starts from a clean dialog. */
export function resetConfirmDialogForTests(): void {
  singleton?.remove();
  singleton = null;
}

/**
 * The console's replacement for `window.alert`: a Shoelace toast, so a
 * non-blocking message never freezes the tab.
 *
 * A toast may carry one action, for the case where the message alone leaves
 * the operator stuck ("your browser blocked the window" needs "open in a new
 * tab" next to it). An action holds the toast open until it is dismissed:
 * a button that disappears after four seconds is a trap.
 *
 * `low` puts it in the bottom corner, for a message about something the person
 * may press again at once: the stack covers a page's own buttons.
 */
export function showToast(
  message: string,
  variant: 'primary' | 'success' | 'neutral' | 'warning' | 'danger' = 'primary',
  action?: { label: string; onClick: () => void },
  low = false
): void {
  const icon =
    variant === 'danger' || variant === 'warning'
      ? 'exclamation-triangle'
      : variant === 'success'
        ? 'check2-circle'
        : 'info-circle';
  const alert = Object.assign(document.createElement('sl-alert'), {
    variant,
    duration: action ? Infinity : 4000,
    closable: true,
  });
  alert.innerHTML = `<sl-icon slot="icon" name="${icon}"></sl-icon>`;
  alert.append(document.createTextNode(message));
  if (action) {
    const button = document.createElement('sl-button');
    button.setAttribute('size', 'small');
    button.setAttribute('variant', 'text');
    button.setAttribute('data-toast-action', '');
    button.textContent = action.label;
    button.addEventListener('click', () => {
      action.onClick();
      void (alert as unknown as { hide: () => Promise<void> }).hide();
    });
    alert.append(button);
  }
  if (low)
    Object.assign(alert.style, {
      display: 'block',
      position: 'fixed',
      insetBlockEnd: '0',
      insetInlineEnd: '0',
      width: '28rem',
      maxWidth: '100%',
      boxSizing: 'border-box',
    });
  document.body.append(alert);
  void (alert as unknown as { toast: () => Promise<void> }).toast();
}

declare global {
  interface HTMLElementTagNameMap {
    'confirm-dialog': ConfirmDialog;
  }
}
