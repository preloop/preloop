import type { ReactiveController, ReactiveControllerHost } from 'lit';
import { isTypingTarget } from '../components/list-selection';
import { letterKeysOn } from '../console-inbox-bulk';
import { typingRun } from './deliberate-press';

const OVERLAY =
  'dialog, sl-dialog, sl-drawer, sl-menu, sl-dropdown, [role="menu"], [role="dialog"], [role="alertdialog"]';

/** Keep the deliberate choice separate from the list's last known position. */
export class DecisionKeys implements ReactiveController {
  private choice?: { target: HTMLElement; id: string };
  private listeners?: AbortController;
  private typing = false;
  private inText = typingRun(
    (event) =>
      isTypingTarget(event) ||
      (event.key.length === 1 && !'ajkdx'.includes(event.key.toLowerCase()))
  );

  constructor(host: ReactiveControllerHost) {
    host.addController(this);
  }

  hostConnected(): void {
    this.listeners = new AbortController();
    const options = { capture: true, signal: this.listeners.signal };
    // Capture even a key the field or a dialog consumes before it disappears.
    window.addEventListener(
      'keydown',
      (event) => {
        this.typing = this.inText(event);
        if (this.typing || event.isComposing) this.clear();
      },
      options
    );
    window.addEventListener('blur', this.clear, options);
    window.addEventListener(
      'sl-show',
      (event) => {
        if (this.overlay(event)) this.clear();
      },
      options
    );
  }

  hostDisconnected(): void {
    this.listeners?.abort();
    this.clear();
  }

  clear = (): void => {
    this.choice = undefined;
  };

  choose(target: HTMLElement, id: string): void {
    target.focus({ preventScroll: true });
    if (target.matches(':focus')) this.choice = { target, id };
  }

  private overlay(event: Event): boolean {
    return event
      .composedPath()
      .some((node) => node instanceof Element && node.matches(OVERLAY));
  }

  blocked(event: KeyboardEvent): boolean {
    return (
      this.typing ||
      event.defaultPrevented ||
      event.isComposing ||
      event.repeat ||
      event.ctrlKey ||
      event.metaKey ||
      event.altKey ||
      event.shiftKey ||
      isTypingTarget(event) ||
      this.overlay(event) ||
      document.documentElement.classList.contains('sl-scroll-lock') ||
      !!document.querySelector(
        'dialog[open], sl-dialog[open], sl-drawer[open], sl-dropdown[open]'
      )
    );
  }

  /** Consume the choice once, including when A only opens Review. */
  take(event: KeyboardEvent, id: string): boolean {
    const choice = this.choice;
    if (
      !choice ||
      choice.id !== id ||
      event.composedPath()[0] !== choice.target ||
      !choice.target.matches(':focus') ||
      this.blocked(event) ||
      !letterKeysOn()
    )
      return false;
    this.clear();
    event.preventDefault();
    return true;
  }
}
