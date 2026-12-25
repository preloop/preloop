import { pageCrumb } from '../../components/page-crumb';
import { css, html, type TemplateResult } from 'lit';
import { pressConsoleLink } from '../../console-transition';
import { hasPermission, type UserPermissions } from '../../permissions';
import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import {
  FLOW_TABS,
  flowTabHref,
  flowTabFromSearch,
  CASE_FILTERS,
  caseLocation,
} from './flow-console-page';

/** Keep the import and read placeholders on the detail page's responsive grid. */
export const flowDetailLayout = css`
  .flow-page {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sl-spacing-medium);
  }
  .flow-actions resource-actions {
    width: max-content;
  }
  .flow-grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(16rem, 20rem);
    gap: var(--sl-spacing-large);
    align-items: start;
  }
  .flow-main {
    display: grid;
    gap: var(--sl-spacing-medium);
    min-width: 0;
  }
  .flow-card,
  .flow-facts,
  .flow-related {
    background: var(--console-surface, var(--sl-color-neutral-50));
    border-radius: var(--sl-border-radius-large);
    padding: var(--sl-spacing-medium) var(--sl-spacing-large);
  }
  .flow-card h2,
  .flow-related h2,
  .cases-head h2 {
    margin: 0 0 var(--sl-spacing-small);
    font-size: var(--console-text-card-title);
    font-weight: 600;
  }
  .flow-facts {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: var(--sl-spacing-medium);
  }
  .flow-facts > div {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sl-spacing-2x-small);
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .flow-facts strong,
  .case-link,
  .flow-card {
    font-size: var(--console-text-body);
  }
  .flow-facts strong {
    font-weight: 600;
  }
  .fact-label {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  .fact-link,
  .flow-card a,
  .case-note a {
    color: var(--console-link-color);
  }
  .flow-related {
    display: grid;
    gap: var(--sl-spacing-2x-small);
  }
  .related-row {
    display: flex;
    align-items: center;
    gap: var(--sl-spacing-small);
    min-height: 2rem;
    color: var(--sl-color-neutral-700);
    text-decoration: none;
    font-size: var(--console-text-meta);
    overflow-wrap: anywhere;
  }
  .related-row:hover,
  .related-row:focus-visible {
    color: var(--sl-color-primary-600);
  }
  .related-row .grow {
    flex: 1;
    min-width: 0;
  }
  .cases {
    padding-inline: 0;
    padding-bottom: 0;
  }
  .cases-head,
  .cases-foot,
  .case-note {
    padding-inline: var(--sl-spacing-large);
  }
  #cases-title {
    scroll-margin-top: var(--sl-spacing-large);
  }
  .cases-head .fact-link {
    font-size: var(--console-text-meta);
    display: inline-flex;
    align-items: center;
    margin-inline-end: var(--sl-spacing-medium);
  }
  .cases-head {
    padding-bottom: var(--sl-spacing-small);
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-small);
    align-items: baseline;
    justify-content: space-between;
  }
  .case-filters {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-2x-small);
  }
  .case-note button,
  .case-filters button {
    font: inherit;
    font-size: var(--console-text-meta);
    background: none;
    color: var(--console-meta-color);
    border: 1px solid var(--console-hairline);
    border-radius: var(--sl-border-radius-pill);
    padding: var(--sl-spacing-3x-small) var(--sl-spacing-small);
    cursor: pointer;
  }
  .case-filters button[aria-pressed='true'] {
    color: var(--sl-color-neutral-900);
    border-color: var(--sl-color-primary-600);
  }
  .case-note button {
    color: var(--console-link-color);
    margin-inline-start: var(--sl-spacing-small);
  }
  .case-list {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .case-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto minmax(8rem, auto);
    gap: var(--sl-spacing-medium);
    align-items: center;
    padding: var(--sl-spacing-small) var(--sl-spacing-large);
    border-top: 1px solid var(--console-hairline);
  }
  .case-time {
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
    text-align: right;
  }
  .stroke {
    display: inline-block;
    width: 12em;
    max-width: 100%;
    height: 0.8em;
    border-radius: var(--sl-border-radius-small);
    background: var(--console-hover-tint, var(--sl-color-neutral-200));
    vertical-align: middle;
  }
  h1 .stroke {
    width: min(10em, 45vw);
  }
  .flow-facts .stroke {
    width: min(8em, 80%);
  }
  .case-row[data-skeleton-row] > .stroke:nth-child(2) {
    width: 5em;
  }
  .cases .first-placeholder {
    width: 4em;
  }
  .case-row[data-skeleton-row] {
    min-height: calc(2 * var(--sl-spacing-medium));
  }
  @media (max-width: 1099px) {
    .flow-grid {
      grid-template-columns: minmax(0, 1fr);
    }
  }
  @media (max-width: 767px) {
    .cases-head,
    .cases-foot,
    .case-row,
    .case-note {
      padding-inline: var(--sl-spacing-medium);
    }
    .case-filters button {
      padding-inline: var(--sl-spacing-x-small);
    }
    .flow-facts {
      grid-template-columns: repeat(2, minmax(0, 1fr));
      align-items: start;
    }
    .case-time {
      min-height: 1lh;
      display: flex;
      flex-direction: row-reverse;
      justify-content: flex-end;
      gap: var(--sl-spacing-small);
      grid-column: 1 / -1;
      text-align: left;
    }
    .case-row {
      grid-template-columns: minmax(0, 1fr) auto;
      row-gap: var(--sl-spacing-2x-small);
    }
    .edit-foot {
      flex-direction: column-reverse;
    }
  }
  @media (max-width: 767px), (pointer: coarse) {
    .case-row[data-skeleton-row] > .case-subject,
    .case-note button,
    .cases-head .fact-link,
    .case-subject a,
    .related-row,
    .case-filters button {
      min-height: 44px;
    }
    .case-subject a {
      min-width: 44px;
    }
    .case-filters button {
      min-width: 44px;
      justify-content: center;
      display: inline-flex;
      align-items: center;
    }
    .edit-foot sl-button::part(base),
    .pager sl-button::part(base) {
      min-height: 44px;
      align-items: center;
    }
  }
`;

export function pendingCaseRows(): TemplateResult[] {
  return Array.from(
    { length: 12 },
    () =>
      html` <div class="case-row" data-skeleton-row aria-hidden="true">
        <span class="case-subject"><span class="stroke"></span></span>
        <span class="stroke"></span>
        <span class="case-time"><span class="stroke"></span></span>
      </div>`
  );
}

export function flowDetailRoute(
  path: string,
  search: string,
  permissions: UserPermissions
): ConsoleRouteShape | undefined {
  if (
    !hasPermission(permissions, 'view_flows') ||
    new URLSearchParams(search).get('edit') === 'true'
  )
    return;
  const tab = flowTabFromSearch(search);
  const { filter } = caseLocation(search);
  const facts = [
    'Trigger',
    'Model',
    'Runs',
    'Failure rate',
    'Avg duration',
    'Last success',
  ];
  if (hasPermission(permissions, 'view_cost')) facts.push('Metered cost');
  const stroke = html`<span aria-hidden="true" class="stroke"></span>`;
  return {
    heading: 'Flow',
    pending: {
      styles: [flowDetailLayout],
      content: html`<div class="flow-page">
        <div class="page-top">
          ${pageCrumb([{ label: 'Flows', href: '/console/flows' }], 'Flow')}
          <header class="flow-head page-head">
            <div class="flow-title">
              <h1 tabindex="-1">Flow ${stroke}</h1>
              <p class="flow-sentence page-state">${stroke}</p>
            </div>
            <div class="flow-actions page-actions" inert aria-hidden="true">
              <sl-button disabled variant="primary"
                >${hasPermission(permissions, 'edit_flows') ? 'Edit flow' : 'Open runs'}</sl-button
              >
              <sl-button disabled
                ><sl-icon name="three-dots-vertical"></sl-icon
              ></sl-button>
            </div>
          </header>
          <nav class="flow-tabs page-tabs" aria-label="Flow views">
            ${FLOW_TABS.map(({ id, label }) => html`<a href=${flowTabHref(path, search, id)} @pointerdown=${pressConsoleLink} aria-current=${tab === id ? 'page' : 'false'}>${label}</a>`)}
          </nav>
        </div>
        <div class="flow-grid">
          <div class="flow-main">
            <section class="flow-facts" data-skeleton-facts>
              ${facts.map((label) => html`<div><span class="fact-label">${label}</span><strong>${stroke}</strong></div>`)}
            </section>
            <section class="flow-card cases">
              <div class="cases-head">
                <div>
                  <h2>Recent cases</h2>
                </div>
                <div class="case-filters" inert aria-hidden="true">
                  ${CASE_FILTERS.map(({ id, label }) => html`<button disabled aria-pressed=${filter === id}>${label}</button>`)}
                </div>
              </div>
              ${pendingCaseRows()}
            </section>
          </div>
          <aside class="flow-related">
            <h2>Related</h2>
            ${[1, 2, 3, 4].map(() => html`<span class="related-row" data-skeleton-row>${stroke}</span>`)}
          </aside>
        </div>
      </div>`,
    },
  };
}
