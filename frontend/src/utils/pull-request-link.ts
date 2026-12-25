import { html, nothing } from 'lit';

/** A link a worker declared. Only plain web addresses are ever rendered. */
export function pullRequestLink(reference: string): unknown {
  try {
    const url = new URL(reference);
    if (
      !['https:', 'http:'].includes(url.protocol) ||
      url.username ||
      url.password
    )
      return nothing;
    return html`<a href=${url.href} target="_blank" rel="noopener noreferrer"
      >${url.host}${url.pathname}</a
    >`;
  } catch {
    return nothing;
  }
}
