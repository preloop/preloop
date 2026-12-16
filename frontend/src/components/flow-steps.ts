import { css, html, nothing } from 'lit';

/**
 * The step list of a flow editor: "1 Change · 2 Review · 3 Saved" for an
 * edit, four steps for New flow. The current step is marked for assistive
 * technology; earlier steps read as done.
 */
export function renderFlowSteps(labels: readonly string[], current: number) {
  return html`<ol class="flow-steps" aria-label="Steps">
    ${labels.map(
      (label, index) =>
        html`<li
          data-step=${index + 1}
          class=${
            index + 1 === current
              ? 'current'
              : index + 1 < current
                ? 'done'
                : ''
          }
          aria-current=${index + 1 === current ? 'step' : nothing}
        >
          <span class="n" aria-hidden="true">${index + 1}</span>${label}
        </li>`
    )}
  </ol>`;
}

export const flowStepsStyles = css`
  ol.flow-steps {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sl-spacing-medium);
    list-style: none;
    margin: 0 0 var(--sl-spacing-medium);
    padding: 0;
    color: var(--console-meta-color);
    font-size: var(--console-text-meta);
  }
  ol.flow-steps li {
    display: inline-flex;
    align-items: center;
    gap: var(--sl-spacing-x-small);
  }
  ol.flow-steps .n {
    display: inline-grid;
    place-items: center;
    width: 1.25rem;
    height: 1.25rem;
    border-radius: 50%;
    border: 1px solid var(--console-hairline);
    font-size: var(--console-text-meta);
  }
  ol.flow-steps li.current {
    color: var(--sl-color-neutral-900);
    font-weight: 600;
  }
  ol.flow-steps li.current .n {
    border-color: var(--sl-color-primary-600);
    color: var(--sl-color-primary-600);
  }
  ol.flow-steps li.done .n {
    background: var(--console-hover-tint);
  }
`;
