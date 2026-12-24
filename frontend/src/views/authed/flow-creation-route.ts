import { pageCrumb } from '../../components/page-crumb';
import { css, html } from 'lit';
import { flowStepsStyles, renderFlowSteps } from '../../components/flow-steps';
import { hasPermission, type UserPermissions } from '../../permissions';
import type { ConsoleRouteShape } from '../../components/console-route-skeleton';
import { flowDetailLayout } from './flow-detail-route';

export function flowCreationRoute(
  search: string,
  permissions: UserPermissions
): ConsoleRouteShape | undefined {
  const params = new URLSearchParams(search);
  if (
    !hasPermission(permissions, 'create_flows') ||
    (params.get('setup') === 'reviews' && !params.has('preset_id'))
  )
    return;
  return {
    heading: 'New flow',
    pending: {
      styles: [
        flowDetailLayout,
        flowStepsStyles,
        css`
          .flow-page {
            gap: var(--sl-spacing-medium);
          }
          ol.flow-steps {
            margin-bottom: 0;
          }
          .flow-card p {
            margin-block: var(--sl-spacing-large);
          }
          @media (max-width: 767px) {
            .flow-head {
              gap: 0;
            }
            .flow-crumb {
              min-height: 44px;
              margin-bottom: var(--sl-spacing-medium);
            }
            .flow-sentence {
              min-height: 0;
            }
            ol.flow-steps {
              gap: var(--sl-spacing-small);
              justify-content: space-between;
            }
            ol.flow-steps li {
              gap: var(--sl-spacing-2x-small);
            }
            .flow-card {
              padding: var(--sl-spacing-medium);
            }
          }
        `,
      ],
      content: html`<div class="flow-page">
        <div class="page-top">
          ${pageCrumb([{ label: 'Flows', href: '/console/flows' }], 'New flow')}
          <header class="flow-head page-head">
            <div class="flow-title">
              <h1 tabindex="-1">New flow</h1>
              <p class="flow-sentence page-state">
                Choose the event and what happens next.
              </p>
            </div>
          </header>
        </div>
        ${renderFlowSteps(['Preset', 'Setup', 'Review', 'Saved'], 1)}
        <div class="flow-grid">
          <div class="flow-card">
            <h2>Choose a preset</h2>
            ${Array.from({ length: 6 }, () => html`<p data-preset><span class="stroke"></span><br /><span class="stroke"></span></p>`)}
          </div>
        </div>
      </div>`,
    },
  };
}
