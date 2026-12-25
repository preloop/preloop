import { html, type TemplateResult } from 'lit';

/** What limiting artifact reads does, and that no page sets it yet. */
export function artifactLimits(): TemplateResult {
  return html`<summary>Limit which artifacts someone can read</summary>
    A person or an agent can be limited to artifacts of certain kinds with
    certain labels. They then see no others, in lists or in search. Nobody is
    limited until it is set, and it cannot be set in the console yet: the
    access-control plugin does it.
    <a
      href="https://docs.preloop.ai/guide/artifacts#optional-scoped-readers"
      target="_blank"
      rel="noopener"
      >How the limits work</a
    >`;
}
