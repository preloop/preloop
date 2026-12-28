/** The element with the focus, also inside nested shadow roots. */
export function focusedElement(): HTMLElement | null {
  let active = document.activeElement;
  while (active?.shadowRoot?.activeElement)
    active = active.shadowRoot.activeElement;
  // The control inside a component is replaced with it; keep the component.
  const host = (active?.getRootNode() as ShadowRoot | undefined)?.host;
  const found = host?.localName.startsWith('sl-') ? host : active;
  return found instanceof HTMLElement && found !== document.body ? found : null;
}
