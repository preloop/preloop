import type { LitElement } from 'lit';

/** A single reviewed handoff. No draft is persisted, serialized or replayed. */
export interface FormRequest {
  id: string;
  email?: string;
  /** Ids of the objects to open the form for, by registry field. */
  chosen?: Readonly<Record<string, string>>;
  /** Fields about to be filled, so the form shows their controls. */
  fields?: readonly string[];
  signal: AbortSignal;
}

export interface FormHost extends LitElement {
  openConsoleForm(request: FormRequest): Promise<void>;
}

/** Shoelace skips its initial-focus event for a dialog mounted already open. */
export async function focusFormTitle(
  host: LitElement,
  signal: AbortSignal,
  selector?: string
): Promise<void> {
  await host.updateComplete;
  const form = selector
    ? host.renderRoot.querySelector<LitElement>(selector)
    : host;
  await form?.updateComplete;
  const dialog =
    form?.renderRoot.querySelector<HTMLElementTagNameMap['sl-dialog']>(
      'sl-dialog[open]'
    );
  if (!dialog || signal.aborted || !dialog.isConnected) return;
  await dialog.updateComplete;
  const title = dialog.shadowRoot?.querySelector<HTMLElement>('[part="title"]');
  if (!title || signal.aborted) return;
  dialog.setAttribute('data-console-form', '');
  title.tabIndex = -1;
  const focus = (): void => {
    if (dialog.open && dialog.isConnected && !signal.aborted)
      title.focus({ preventScroll: true });
  };
  const initial = (event: Event): void => {
    event.preventDefault();
    focus();
  };
  const clear = (): void => {
    dialog.removeEventListener('sl-initial-focus', initial);
    dialog.removeAttribute('data-console-form');
    signal.removeEventListener('abort', clear);
  };
  dialog.addEventListener('sl-initial-focus', initial, { once: true, signal });
  dialog.addEventListener('sl-after-hide', clear, { once: true, signal });
  signal.addEventListener('abort', clear, { once: true });
  requestAnimationFrame(focus);
}
