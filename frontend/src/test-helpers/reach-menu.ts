import type { ResourceActions } from '../components/resource-actions';

/**
 * Do what a person does before reading a row's menu: reach its button.
 *
 * `resource-actions` builds its menu items then, not when the row is drawn.
 * A test that reads the items without this finds none, which also makes a
 * check for a missing action pass for the wrong reason.
 */
export async function reachMenu(
  actions: Element | null | undefined
): Promise<void> {
  const host = actions as ResourceActions | null | undefined;
  await host?.updateComplete;
  host?.shadowRoot
    ?.querySelector('sl-dropdown > [slot="trigger"]')
    ?.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
  await host?.updateComplete;
}
