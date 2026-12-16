import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  consoleSwitchState,
  getConsolePreferences,
  isNewConsole,
  setNewConsole,
  subscribeConsolePreferences,
} from '../utils/console-preferences';
import { showToast } from './confirm-dialog';

/** A direct menu item so Shoelace's roving focus and selection work in both frames. */
@customElement('console-frame-switch')
export class ConsoleFrameSwitch extends LitElement {
  static styles = css`
    :host {
      display: flex;
      box-sizing: border-box;
      align-items: center;
      gap: var(--sl-spacing-x-small);
      min-height: 44px;
      padding: var(--sl-spacing-x-small) var(--sl-spacing-medium);
      padding-inline-start: calc(
        var(--sl-spacing-large) + var(--sl-spacing-2x-small)
      );
      color: var(--sl-color-neutral-700);
      font-size: var(--console-text-body);
      line-height: var(--sl-line-height-dense);
      cursor: pointer;
    }
    :host([hidden]) {
      display: none;
    }
    :host(:hover),
    :host(:focus-visible) {
      background: var(--console-hover-tint);
      color: var(--sl-color-neutral-1000);
    }
    :host(:focus-visible) {
      outline: var(--sl-focus-ring);
      outline-offset: calc(-1 * var(--sl-focus-ring-width));
    }
    sl-icon {
      font-size: var(--sl-font-size-medium);
    }
    small {
      display: block;
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
  `;

  private unsubscribe?: () => void;

  connectedCallback(): void {
    super.connectedCallback();
    this.setAttribute('role', 'menuitem');
    this.tabIndex = -1;
    this.unsubscribe = subscribeConsolePreferences(() => this.requestUpdate());
    this.addEventListener('click', this.selectFrame);
    this.addEventListener('keydown', this.keyDown);
  }

  disconnectedCallback(): void {
    this.unsubscribe?.();
    this.removeEventListener('click', this.selectFrame);
    this.removeEventListener('keydown', this.keyDown);
    super.disconnectedCallback();
  }

  private keyDown = (event: KeyboardEvent): void => {
    if (this.closest('sl-menu') || !['Enter', ' '].includes(event.key)) return;
    event.preventDefault();
    this.click();
  };

  private selectFrame = async (): Promise<void> => {
    if (consoleSwitchState() !== 'ready') return;
    const on = !isNewConsole();
    const scope = getConsolePreferences().scope;
    this.dispatchEvent(
      new CustomEvent('console-frame-select', { bubbles: true, composed: true })
    );
    try {
      // The shell announces a successful switch in its live region.
      await setNewConsole(on);
    } catch {
      if (scope !== getConsolePreferences().scope) return;
      showToast('Could not save your view.', 'warning', {
        label: 'Retry',
        onClick: () => {
          if (scope === getConsolePreferences().scope && on !== isNewConsole())
            void this.selectFrame();
        },
      });
    }
  };

  protected render(): TemplateResult | typeof nothing {
    const state = consoleSwitchState();
    this.hidden = state === 'hidden';
    this.inert = this.hidden || state === 'loading';
    this.setAttribute(
      'aria-busy',
      String(state === 'saving' || state === 'loading')
    );
    this.setAttribute('aria-disabled', String(state !== 'ready'));
    if (this.inert) return nothing;
    return html`
      <sl-icon name="layers" aria-hidden="true"></sl-icon>
      <span>
        <span>${isNewConsole() ? 'Switch back' : 'Try the new console'}</span>
        <small
          >${state === 'saving' ? 'Saving…' : 'Only your view changes.'}</small
        >
      </span>
    `;
  }
}
