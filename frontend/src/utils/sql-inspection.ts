import { visibleLine } from './visible-text';
import { html, nothing, type TemplateResult } from 'lit';
import type { ApprovalRuleContext } from '../types';

/** Render the stored reading in statement order without echoing query text. */
export function sqlStatements(
  inspection: NonNullable<ApprovalRuleContext['sql_inspection']>
): TemplateResult {
  return html`
    ${inspection.statements.map(
      ({ kind, relations }) =>
        html`<div>
          <code
            ><bdi
              >${visibleLine([kind, relations.join(', ')].filter(Boolean).join(' '))}</bdi
            ></code
          >
        </div>`
    )}
    ${inspection.complete ? nothing : html`<p>The SQL could not be fully read.</p>`}
  `;
}
