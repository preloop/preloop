import { html } from 'lit';
import { outcomeLabel } from './what-this-allows';

/** The tool evaluator cannot decide access to a model for an unknown caller. */
export function modelAccess(
  alias: string,
  enabled: boolean
): ReturnType<typeof html> {
  return html`<div>
    <strong>What this allows</strong>
    <p>
      <sl-badge class="chip" variant="neutral" pill
        >${outcomeLabel('indeterminate')}</sl-badge
      >
      ${enabled ? 'A call to ' + alias + ' still depends on the caller’s model access and the provider’s sign-in check.' : 'This change does not enable calls to ' + alias + '.'}
    </p>
    <p class="muted">An unassigned alias gains no access. Nothing ran.</p>
  </div>`;
}
