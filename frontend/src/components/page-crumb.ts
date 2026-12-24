import { html, svg, type TemplateResult } from 'lit';

/** Drawn here, not fetched: the header must not wait for an icon file. */
const chevron = html`<svg
  viewBox="0 0 16 16"
  width="12"
  height="12"
  aria-hidden="true"
>
  ${svg`<path d="m6 3 5 5-5 5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"></path>`}
</svg>`;

/** A page above the current one: its name, where it opens, and its own click. */
export interface CrumbLink {
  label: string;
  href: string;
  open?: (event: MouseEvent) => void;
}

/**
 * The way back on every detail page, in one place and one form:
 * "Tools > Northwind". Replaces "← Tools" and "Back to models".
 *
 * @param links - The pages above this one, outermost first.
 * @param current - The name of this page.
 * @param slot - Slot for a header that takes the breadcrumb, if any.
 * @returns The breadcrumb, styled by `pageFrameStyles`.
 */
export function pageCrumb(
  links: readonly CrumbLink[],
  current: unknown,
  slot = ''
): TemplateResult {
  return html`<nav class="page-crumb" aria-label="Breadcrumb" slot=${slot}>
    ${links.map(
      ({ label, href, open }) =>
        html`<a href=${href} @click=${(event: MouseEvent) => open?.(event)}
            >${label}</a
          >${chevron}`
    )}<span aria-current="page">${current}</span>
  </nav>`;
}
