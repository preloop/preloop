import { css, html, LitElement, nothing, unsafeCSS } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import { isNewConsole } from '../utils/console-preferences';
import choices from '../console-pin-options';
import {
  listPin,
  pinsAvailable,
  readPins,
  savePin,
  watchPins,
  type PinPage,
  type PinnedView,
} from '../console-pins';
import { currentConsoleSession } from '../console-session';
import consoleStyles from '../styles/console-styles.css?inline';

/** Route reader for lists whose structured controls originally lived only in memory. */
export function readPinOptions(page: PinPage): Record<string, string> {
  if (!isNewConsole()) return {};
  const params = new URLSearchParams(location.search);
  // Flows parses both pinned and shareable status and range values itself.
  // Leave them out of pin validation so e.g. 7d cannot discard view and sort.
  if (page === 'flows') {
    params.delete('status');
    params.delete('range');
  }
  const input = Object.fromEntries(
    Object.keys(choices[page])
      .filter((key) => params.has(key))
      .map((key) => [
        key,
        params
          .get(key)
          ?.replace('Needs review', 'Needs_review')
          .replace('Device reporting', 'Device_reporting'),
      ])
  );
  const parsed = listPin(page, input)?.descriptor.filters.options;
  return parsed
    ? Object.fromEntries(Object.keys(input).map((key) => [key, parsed[key]]))
    : {};
}

export function pinControl(page: PinPage, selection: Record<string, unknown>) {
  if (!currentConsoleSession()?.enabled || !isNewConsole()) return nothing;
  return html`<pin-view .pin=${listPin(page, selection)}></pin-view>`;
}

@customElement('pin-view')
export class PinView extends LitElement {
  @property({ attribute: false }) pin: PinnedView | null = null;
  @state() private busy = false;
  @state() private error = '';
  private stop?: () => void;
  static styles = [
    unsafeCSS(consoleStyles),
    css`
      :host {
        display: inline-flex;
        flex-wrap: wrap;
        align-items: center;
        gap: var(--sl-spacing-x-small);
        max-width: 100%;
      }
      :host([hidden]) {
        display: none;
      }
      button {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: var(--sl-spacing-x-small);
        min-height: 2rem;
        color: var(--console-link-color);
        border: 0;
        background: none;
        font: inherit;
        font-size: var(--console-text-meta);
        white-space: nowrap;
        cursor: pointer;
        padding: 0 var(--sl-spacing-x-small);
      }
      button:focus-visible {
        outline: 2px solid currentColor;
        border-radius: var(--sl-border-radius-small);
      }
      button:hover {
        text-decoration: underline;
      }
      button[aria-disabled='true'] {
        color: var(--console-meta-color);
        cursor: default;
      }
      span {
        font-size: var(--console-text-meta);
      }
      @media (max-width: 767px), (pointer: coarse) {
        button {
          min-height: 44px;
        }
      }
    `,
  ];
  connectedCallback(): void {
    super.connectedCallback();
    this.stop = watchPins(() => this.requestUpdate());
  }
  disconnectedCallback(): void {
    this.stop?.();
    super.disconnectedCallback();
  }
  protected willUpdate(): void {
    this.hidden = !pinsAvailable();
    if (this.lastView !== this.pin?.id) this.error = '';
    this.lastView = this.pin?.id;
  }
  private lastView?: string;
  private async toggle(pin: PinnedView | null, remove: boolean): Promise<void> {
    if (this.busy || !this.isConnected || this.hidden) return;
    if (!pin) {
      this.error =
        'This view can’t be pinned. Clear private filters or choose a relative date range.';
      return;
    }
    this.error = '';
    this.busy = true;
    try {
      await savePin(pin, remove);
    } catch (error) {
      if (this.pin?.id === pin.id) this.error = (error as Error).message;
    } finally {
      this.busy = false;
    }
  }
  render(): unknown {
    if (this.hidden) return nothing;
    const pin = this.pin;
    const remove = !!pin && readPins().some((item) => item.id === pin.id);
    const label = remove ? 'Unpin view' : 'Pin view';
    return html`<button
        type="button"
        data-action=${remove ? 'view.unpin' : 'view.pin'}
        aria-pressed=${String(remove)}
        aria-busy=${String(this.busy)}
        aria-disabled=${String(this.busy || !pin)}
        title=${pin ? pin.name + ' · ' + pin.summary + ' · Search text is excluded.' : 'This selection cannot be pinned.'}
        @click=${() => this.toggle(pin, remove)}
      >
        <sl-icon
          name=${remove ? 'pin-angle-fill' : 'pin-angle'}
          aria-hidden="true"
        ></sl-icon>
        ${this.busy ? 'Saving…' : label}
      </button>
      ${this.error ? html`<span role="alert">${this.error}</span>` : nothing}`;
  }
}
declare global {
  interface HTMLElementTagNameMap {
    'pin-view': PinView;
  }
}
