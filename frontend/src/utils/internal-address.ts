import { html, type TemplateResult } from 'lit';

/** The code the API sends when the operator blocks an internal address. */
export const INTERNAL_ADDRESS = 'internal_address';

export const RUNNER_GUIDE_URL =
  'https://docs.preloop.ai/guide/tools/runner-mcp/';

/** The saved error of a blocked server, word for word as the API writes it. */
export const INTERNAL_ADDRESS_MESSAGE =
  'This is an internal address, so Preloop cannot connect to it. ' +
  `You can connect a local server through a runner: ${RUNNER_GUIDE_URL}`;

/**
 * An error sentence, with the runner guide as a link where it names the guide.
 *
 * Only that one address becomes a link. Everything else stays text, because a
 * saved error can repeat words from another server.
 *
 * @param message The sentence from the API.
 */
export function withGuideLink(message: string): TemplateResult | string {
  const at = message.indexOf(RUNNER_GUIDE_URL);
  if (at < 0) return message;
  return html`${message.slice(0, at)}<a
      href=${RUNNER_GUIDE_URL}
      target="_blank"
      rel="noopener noreferrer"
      style="color: var(--console-link-color)"
      >runner guide</a
    >${message.slice(at + RUNNER_GUIDE_URL.length)}`;
}
