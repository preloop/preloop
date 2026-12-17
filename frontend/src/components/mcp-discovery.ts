import { html, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';

/** Discovery changes the advertised endpoint without changing access. */
export function mcpEndpoint(slug: string, discovery: boolean): string {
  const path = slug ? '/sets/' + encodeURIComponent(slug) : '';
  return (
    window.location.origin + '/mcp/v1' + path + (discovery ? '/discovery' : '')
  );
}

export function discoveryToggle(
  enabled: boolean,
  onChange: (enabled: boolean) => void
): TemplateResult {
  return html`<sl-switch
    .checked=${enabled}
    help-text="Let the agent search for tools as needed. The same access and approval rules apply."
    @sl-change=${(event: Event) => onChange((event.target as HTMLInputElement).checked)}
    >Discovery mode</sl-switch
  >`;
}
