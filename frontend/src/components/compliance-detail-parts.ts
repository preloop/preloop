import { consoleHref } from '../console-route-aliases';
/**
 * Pieces the Compliance detail pages (extension, device) share: the state
 * chip, timestamps, a facts list that names missing fields once, and styles.
 */
import { css, html, nothing, type TemplateResult } from 'lit';
import '@shoelace-style/shoelace/dist/components/badge/badge.js';
import { formatLocalDateTime, formatRelativeTime } from '../utils/date';

/** Carry only list controls across Compliance detail links. */
export function complianceHref(path = '/console/settings/compliance'): string {
  const params = new URLSearchParams(location.search);
  const list = new URLSearchParams();
  for (const key of ['tab', 'kind', 'agent', 'legacy', 'sort']) {
    const value = params.get(key);
    if (value) list.set(key, value);
  }
  return consoleHref(list.size ? `${path}?${list}` : path);
}

export const NOT_REPORTED = 'Not reported by this device';

/** Where a state falls, best handled first: needs decision, not allowed, approved. */
export function stateRank(state: string | null | undefined): number {
  if (state === 'approved') return 2;
  if (state === 'unapproved') return 1;
  return 0;
}

/** One chip per effective state; variants are literal (DESIGN.md "Chips"). */
export function stateChip(state: string | null | undefined): TemplateResult {
  if (state === 'approved')
    return html`<sl-badge class="chip" variant="success" pill
      >Approved</sl-badge
    >`;
  if (state === 'unapproved')
    return html`<sl-badge class="chip" variant="danger" pill
      >Not allowed</sl-badge
    >`;
  if (state !== 'content_changed' && state !== 'content_unverified')
    return html`<sl-badge class="chip" variant="neutral" pill
      >Unreviewed</sl-badge
    >`;
  const label =
    state === 'content_changed'
      ? 'Changed since approval'
      : 'Content could not be checked';
  return html`<sl-badge class="chip" variant="warning" pill
    >${label}</sl-badge
  >`;
}

/** A neutral chip for an approval that accepts any content; nothing when pinned. */
export function modeChip(
  mode: string | null | undefined
): TemplateResult | typeof nothing {
  if (mode === 'any_version')
    return html`<sl-badge class="chip mode" variant="neutral" pill
      >Any version</sl-badge
    >`;
  if (mode === 'legacy_any_version')
    return html`<sl-badge class="chip mode" variant="neutral" pill
      >Approved (any version, from before pinning)</sl-badge
    >`;
  return nothing;
}

export function when(
  value: string | null | undefined,
  never = 'Never'
): TemplateResult {
  return value
    ? html`<time title=${formatLocalDateTime(value)} datetime=${value}
        >${formatRelativeTime(value)}</time
      >`
    : html`<span class="meta">${never}</span>`;
}

export type Fact = [label: string, value: TemplateResult | string | null];

/**
 * Known facts as a definition list; the missing ones collapse into one
 * muted line instead of a column of "not reported".
 */
export function factList(
  facts: Fact[],
  missingText = NOT_REPORTED
): TemplateResult {
  const known = facts.filter(([, value]) => value !== null && value !== '');
  const missing = facts
    .filter(([, value]) => value === null || value === '')
    .map(([label]) => label.toLowerCase());
  return html`${
    known.length
      ? html`<dl class="facts-list">
          ${known.map(
            ([label, value]) =>
              html`<dt>${label}</dt>
                <dd>${value}</dd>`
          )}
        </dl>`
      : nothing
  }
  ${
    missing.length
      ? html`<p class="not-reported meta" data-testid="not-reported">
          ${missingText}: ${missing.join(', ')}.
        </p>`
      : nothing
  }`;
}

export const shortHash = (value: string): string =>
  value.replace(/^sha256:/, '').slice(0, 12);

export const detailStyles = css`
  :host {
    display: block;
    font-size: var(--console-text-body);
  }
  .content {
    padding: 0 0 var(--sl-spacing-2x-large);
    display: flex;
    flex-direction: column;
    gap: var(--sl-spacing-large);
  }
  a {
    color: var(--console-link-color);
  }
  .back,
  .meta,
  .identity-line {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .header-line {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 10px;
  }
  .detail-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr));
    gap: var(--sl-spacing-large);
    align-items: start;
  }
  .card-title {
    font-size: var(--console-text-card-title);
    font-weight: 600;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  dl.facts-list {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 6px 16px;
    margin: 0;
  }
  dl.facts-list dt {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  dl.facts-list dd {
    margin: 0;
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .not-reported {
    margin: 8px 0 0;
  }
  ul.rows {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  ul.rows > li {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 10px 0;
    border-bottom: 1px solid var(--console-hairline);
  }
  ul.rows > li:first-child {
    padding-top: 0;
  }
  ul.rows > li:last-child {
    border-bottom: 0;
    padding-bottom: 0;
  }
  .row-main {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-width: 0;
  }
  .card-empty,
  .page-message {
    margin: 0;
    color: var(--console-meta-color);
  }
  .page-message {
    min-height: 72px;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--sl-spacing-small);
  }
  .table-scroll {
    overflow-x: auto;
  }
  .styled-table td {
    vertical-align: middle;
  }
  code {
    font-size: var(--console-text-meta);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
    align-items: center;
    margin-top: var(--sl-spacing-small);
  }
`;
