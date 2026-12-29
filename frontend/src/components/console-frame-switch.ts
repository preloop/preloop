import { LitElement, css, html, nothing, type TemplateResult } from 'lit';
import { customElement } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/icon/icon.js';
import {
  CONSOLE_INVALIDATION_KEY,
  consoleSwitchState,
  getConsolePreferences,
  isNewConsole,
  visitingClassic,
  setNewConsole,
  subscribeConsolePreferences,
} from '../utils/console-preferences';
import {
  fetchConsoleAgentWork,
  type ConsoleAgentWork,
} from '../console-preferences-api';
import { confirmDialog, showToast } from './confirm-dialog';

const counted = (count: number, one: string, many: string): string[] =>
  count > 0 ? [`${count} ${count === 1 ? one : many}`] : [];

/** Name what ends. Without an answer from the server, say what may end. */
function whatEnds(work: ConsoleAgentWork | null): string {
  if (!work)
    return (
      'We could not check whether the built-in Preloop agent is working for ' +
      'you. If it is, switching ends its open conversations and drops the ' +
      'changes it has not applied yet.'
    );
  const parts = [
    ...counted(work.conversations, 'open conversation', 'open conversations'),
    ...counted(
      work.changes,
      'change that is not applied yet',
      'changes that are not applied yet'
    ),
  ];
  return `Switching ends your work with the built-in Preloop agent: ${parts.join(' and ')}.`;
}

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
      inline-size: min(16rem, 65vw);
      white-space: normal;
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

  /** Set from the check until the question is answered: clicks do not stack. */
  private asking = false;

  private selectFrame = async (): Promise<void> => {
    if (this.asking || consoleSwitchState() !== 'ready') return;
    const on = !isNewConsole();
    const { scope, impersonating } = getConsolePreferences();
    this.dispatchEvent(
      new CustomEvent('console-frame-select', { bubbles: true, composed: true })
    );
    // Going back ends this person's built-in agent work in every account they
    // belong to. A delegated view saves nothing.
    const choice =
      !on && !impersonating ? await this.confirmSwitchBack() : 'save';
    if (!choice) return;
    try {
      // The shell announces a successful switch in its live region.
      await setNewConsole(on, choice === 'visit');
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

  /**
   * Ask before switching back, if that ends anything. The answer only counts
   * for the person, account, revision and choice it was asked about, and while
   * this switch is mounted.
   */
  private async confirmSwitchBack(): Promise<false | 'save' | 'visit'> {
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
      const work = await fetchConsoleAgentWork();
      if (stale.signal.aborted || !matches()) return false;
      let visit = false;
      const idle = work && !work.conversations && !work.changes;
      const confirmed = await confirmDialog({
        title: 'Switch to Classic?',
        message: idle ? 'You have no open agent work.' : whatEnds(work),
        detail:
          'Saving Classic affects all your accounts. Classic for this tab keeps your conversations and pending changes open.',
        alternative: {
          label: 'Classic for this tab',
          onChoose: () => {
            visit = true;
          },
        },
        confirmLabel: idle ? 'Save Classic' : 'Switch and end it',
        cancelLabel: 'Stay in New',
        variant: idle ? 'primary' : 'danger',
        consoleForm: true,
        signal: stale.signal,
        returnFocusOnCancel:
          root.querySelector<HTMLElement>('.user-menu-trigger') ?? this,
      });
      if (stale.signal.aborted || !matches()) return false;
      return visit ? 'visit' : confirmed ? 'save' : false;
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
        <span
          >${isNewConsole() ? 'Switch back' : visitingClassic() ? 'Return to New' : 'Try the new console'}</span
        >
        <small
          >${
            state === 'saving'
              ? 'Saving…'
              : isNewConsole() && !getConsolePreferences().impersonating
                ? 'Asks if work is open.'
                : visitingClassic() || getConsolePreferences().impersonating
                  ? 'Only your view changes.'
                  : 'Saving Classic later ends open agent conversations and pending changes across accounts.'
          }</small
        >
      </span>
    `;
  }
}
