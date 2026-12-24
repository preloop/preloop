import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  CONSOLE_INVALIDATION_KEY,
  consoleSwitchState,
  getConsolePreferences,
  isNewConsole,
  setNewConsole,
  subscribeConsolePreferences,
} from '../utils/console-preferences';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { confirmDialog, showToast } from './confirm-dialog';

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
    this.lifetime?.abort();
    super.disconnectedCallback();
  }

  private keyDown = (event: KeyboardEvent): void => {
    if (this.closest('sl-menu') || !['Enter', ' '].includes(event.key)) return;
    event.preventDefault();
    this.click();
  };

  /** Set while the switch-back question is open, so clicks do not stack. */
  private asking = false;

  private selectFrame = async (): Promise<void> => {
    if (this.asking || consoleSwitchState() !== 'ready') return;
    const on = !isNewConsole();
    const { scope, impersonating } = getConsolePreferences();
    this.dispatchEvent(
      new CustomEvent('console-frame-select', { bubbles: true, composed: true })
    );
    // Turning a saved choice off stops this person's built-in agent work in
    // every account they belong to. A delegated view saves nothing.
    if (!on && !impersonating) {
      this.asking = true;
      const working = await this.hasAgentWork();
      this.asking = false;
      // The person, account or view may have changed during the read.
      if (
        !this.isConnected ||
        scope !== getConsolePreferences().scope ||
        !isNewConsole() ||
        consoleSwitchState() !== 'ready'
      )
        return;
      if (working && !(await this.confirmSwitchBack())) return;
    }
    try {
      // The shell announces a successful switch in its live region.
      await setNewConsole(on);
    } catch {
      const { revision, scope: currentScope } = getConsolePreferences();
      if (!this.isConnected || scope !== currentScope) return;
      showToast('Could not save your view.', 'warning', {
        label: 'Retry',
        onClick: () => {
          if (
            this.isConnected &&
            scope === getConsolePreferences().scope &&
            impersonating === getConsolePreferences().impersonating &&
            revision === getConsolePreferences().revision &&
            on !== isNewConsole()
          )
            void this.selectFrame();
        },
      });
    }
  };

  /** Whether anything would stop. A slow or failed read asks, to be safe. */
  private async hasAgentWork(): Promise<boolean> {
    try {
      const response = await fetchWithAuth(
        `${REST_API_PREFIX}/console/me/agent-work`,
        { signal: AbortSignal.timeout(2000) }
      );
      if (!response.ok) return true;
      const body = (await response.json()) as { active?: boolean };
      return body.active !== false;
    } catch {
      return true;
    }
  }

  /**
   * Ask before switching back. The answer only counts for the person, account,
   * revision and choice it was asked about, and while this switch is mounted.
   */
  private async confirmSwitchBack(): Promise<boolean> {
    const asked = getConsolePreferences();
    const matches = (): boolean => {
      const now = getConsolePreferences();
      return (
        this.isConnected &&
        now.scope === asked.scope &&
        now.revision === asked.revision &&
        now.impersonating === asked.impersonating &&
        isNewConsole() &&
        consoleSwitchState() === 'ready'
      );
    };
    const stale = new AbortController();
    window.addEventListener(
      'storage',
      (event) => {
        if (event.key === CONSOLE_INVALIDATION_KEY) stale.abort();
      },
      { signal: stale.signal }
    );
    const unsubscribe = subscribeConsolePreferences(() => {
      if (!matches()) stale.abort();
    });
    this.lifetime = stale;
    const root = this.getRootNode() as Document | ShadowRoot;
    this.asking = true;
    try {
      const confirmed = await confirmDialog({
        title: 'Switch back to Classic?',
        message:
          'This stops your built-in agent work in all your accounts. ' +
          'Live conversations end, running work is stopped and pending ' +
          'changes are cancelled.',
        detail:
          'Your history stays. Work started by other people is not affected.',
        confirmLabel: 'Stop my work and switch back',
        cancelLabel: 'Keep the new console',
        variant: 'danger',
        consoleForm: true,
        signal: stale.signal,
        returnFocusOnCancel:
          root.querySelector<HTMLElement>('.user-menu-trigger') ?? this,
      });
      return confirmed && !stale.signal.aborted && matches();
    } finally {
      unsubscribe();
      stale.abort();
      this.asking = false;
      if (this.lifetime === stale) this.lifetime = undefined;
    }
  }

  /** Drops an open switch-back question when the shell goes away. */
  private lifetime?: AbortController;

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
          >${
            state === 'saving'
              ? 'Saving…'
              : isNewConsole() && !getConsolePreferences().impersonating
                ? 'Asks first if your agent is working.'
                : 'Only your view changes.'
          }</small
        >
      </span>
    `;
  }
}
