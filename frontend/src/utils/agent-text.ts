import { html, type TemplateResult } from 'lit';
import { guard } from 'lit/directives/guard.js';
import { unsafeHTML } from 'lit/directives/unsafe-html.js';
import { renderAgentMarkdown } from './markdown';

/**
 * An agent's words as sanitised Markdown. The host needs `agentMarkdownCss`.
 * The text is parsed again only when it changes.
 */
export function agentText(text: string, className = ''): TemplateResult {
  return html`<div class=${('markdown-body ' + className).trim()}>
    ${guard([text], () => unsafeHTML(renderAgentMarkdown(text)))}
  </div>`;
}
