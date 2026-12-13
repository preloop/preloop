import { css, html, nothing, type TemplateResult } from 'lit';
import type { GrantLevel, Subaccount } from '../../../hierarchy-api';
import { GRANT_LEVELS } from './grant-levels';

export const grantScopeStyles = css`
  .scope-preview {
    padding: var(--sl-spacing-small) var(--sl-spacing-medium);
    border-left: 3px solid var(--sl-color-primary-500);
    background: var(--sl-color-neutral-50);
    overflow-wrap: anywhere;
    font-size: var(--sl-font-size-small);
    line-height: 1.5;
  }
`;

/** The list is a snapshot. An all grant also applies to accounts created later. */
export function grantScopePreview(
  subject: string | undefined,
  level: GrantLevel,
  subaccounts: Subaccount[],
  selected: ReadonlySet<string> | null
): TemplateResult {
  const accounts = selected
    ? subaccounts.filter((sub) => selected.has(sub.id))
    : subaccounts;
  return html`
    <div class="scope-preview" role="status">
      <strong>${subject ? `${subject} · ` : ''}${GRANT_LEVELS[level]}</strong>
      <div>
        ${
          selected
            ? 'Selected subaccounts only'
            : 'All current and future subaccounts'
        }
      </div>
      ${
        accounts.length
          ? html`<div>
              ${accounts.length} ${selected ? 'selected' : 'listed'}:
              ${accounts
                .slice(0, 3)
                .map((sub) => sub.name)
                .join(', ')}
              ${accounts.length > 3 ? ` and ${accounts.length - 3} more` : nothing}
            </div>`
          : selected
            ? 'No subaccounts selected.'
            : 'No current subaccounts listed.'
      }
    </div>
  `;
}
