import { html, nothing, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import { until } from 'lit/directives/until.js';
import { fetchWithAuth } from '../api';
import { REST_API_PREFIX } from '../api-path';
import { currentConsoleSession } from '../console-session';

export type McpMode = 'native' | 'discovery' | 'code';

/** Presentation changes the endpoint without changing the tool set. */
export function mcpEndpoint(slug: string, mode: McpMode): string {
  const path = slug ? '/sets/' + encodeURIComponent(slug) : '';
  return (
    window.location.origin +
    '/mcp/v1' +
    path +
    (mode === 'native' ? '' : '/' + mode)
  );
}

async function codeAvailable(signal: AbortSignal): Promise<boolean> {
  const response = await fetchWithAuth(
    REST_API_PREFIX + '/mcp/executions/availability',
    {
      signal,
      cache: 'no-store',
    }
  );
  return response.ok && (await response.json())?.enabled === true;
}

export function mcpModeSelector(
  mode: McpMode,
  onChange: (mode: McpMode) => void
): TemplateResult {
  const session = currentConsoleSession();
  const render = (available: boolean) => selector(mode, onChange, available);
  if (!session?.mcpCodeMode) return render(false);

  // Only setup needs this account check. Share pending reads across tool sets
  // and discard access when the console changes identity or membership.
  const { cache } = session;
  const query = { resource: 'mcp.code.availability' };
  const known = cache.fresh<boolean>(query, 30_000);
  // Keep the same template when a pending read becomes a cache hit so a
  // keyboard selection does not replace the focused select.
  const choice =
    known !== undefined
      ? render(known)
      : cache.read(query, codeAvailable).refresh.then(
          (enabled) => render(enabled && !cache.disposed),
          () => render(false)
        );
  return html`${until(choice, render(false))}`;
}

function selector(
  mode: McpMode,
  onChange: (mode: McpMode) => void,
  available: boolean
): TemplateResult {
  if (available) {
    return html`<label>
        MCP mode
        <select
          @change=${(event: Event) => onChange((event.target as HTMLSelectElement).value as McpMode)}
        >
          <option value="native" ?selected=${mode === 'native'}>Native</option>
          <option value="discovery" ?selected=${mode === 'discovery'}>
            Discovery
          </option>
          <option value="code" ?selected=${mode === 'code'}>
            Code Mode (reads by default)
          </option>
        </select>
      </label>
      ${
        mode === 'code'
          ? html`<p>
              Reconnect to use <code>search</code> and <code>execute</code>. One
              execution can make several reads without a separate client prompt
              for each call. Preloop checks each call. When enabled, protected
              writes require explicit approval.
              <a href="/console/code-executions" target="_blank" rel="noopener"
                >View or cancel an execution</a
              >
            </p>`
          : mode === 'discovery'
            ? html`<small
                >Let the agent search for tools as needed. The same access and
                approval rules apply.</small
              >`
            : nothing
      }`;
  }
  return html`<sl-switch
    .checked=${mode === 'discovery'}
    help-text="Let the agent search for tools as needed. The same access and approval rules apply."
    @sl-change=${(event: Event) => onChange((event.target as HTMLInputElement).checked ? 'discovery' : 'native')}
    >Discovery mode</sl-switch
  >`;
}
