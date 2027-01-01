import { css, html, type TemplateResult } from 'lit';

/** Exact catalog hosts, including regional endpoints. Use null for no logo. */
export const logoHosts = new Map<string, string[] | null>([
  ['deepwiki', ['mcp.deepwiki.com']],
  ['cloudflare', ['mcp.cloudflare.com']],
  ['stripe', ['mcp.stripe.com']],
  ['linear', ['mcp.linear.app']],
  ['notion', ['mcp.notion.com']],
  ['sentry', ['mcp.sentry.dev']],
  ['github', ['api.githubcopilot.com']],
  ['posthog', ['mcp.posthog.com']],
  ['inngest', ['api.inngest.com']],
  ['microsoft-learn', ['learn.microsoft.com']],
  ['context7', ['mcp.context7.com']],
  ['atlassian', ['mcp.atlassian.com']],
  ['supabase', ['mcp.supabase.com']],
  ['neon', ['mcp.neon.tech']],
  ['intercom', ['mcp.intercom.com', 'mcp.eu.intercom.com']],
]);

const byHost = new Map<string, string>();
for (const [id, hosts] of logoHosts) {
  for (const host of hosts ?? []) byHost.set(host, id);
}

/** A saved server's name and tool list are user-controlled. */
export function catalogIdForUrl(url?: string): string | undefined {
  const host = url && URL.parse(url)?.hostname;
  return host ? byHost.get(host) : undefined;
}

/** Only bundled catalog IDs can form an image path. */
export function serverLogo(
  id: string | null | undefined,
  initial?: string
): TemplateResult | undefined {
  if (!id || !logoHosts.get(id)) {
    return initial
      ? html`<span class="initial" aria-hidden="true">${initial}</span>`
      : undefined;
  }
  return html`<img
    class="server-logo"
    src=${`/images/servers/${id}.svg`}
    width="28"
    height="28"
    alt=""
    aria-hidden="true"
  />`;
}

// Keep the vendors' dark artwork legible in either console theme.
export const serverLogoStyles = css`
  .server-logo {
    display: block;
    flex: none;
    box-sizing: border-box;
    width: 1.75rem;
    height: 1.75rem;
    padding: 3px;
    object-fit: contain;
    border-radius: 4px;
    background: white;
  }
`;
