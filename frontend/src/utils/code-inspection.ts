import { html, nothing } from 'lit';
import { visibleLine } from './visible-text';

export const maxScriptCharacters = 256 * 1024;
export const scriptCharacterLimit = maxScriptCharacters.toLocaleString('en-US');

const incompleteWarning =
  'Preloop could not work out every request in this code, so read it before approving.';

export function inspectionWarning(reason?: string) {
  return html`<p>${incompleteWarning}</p>
    ${
      reason
        ? html`<details>
            <summary>Inspection details</summary>
            ${visibleLine(reason)}
          </details>`
        : nothing
    }`;
}

export function requestNote(method: string, path: string): string {
  return method === 'POST' && path === '/graphql' ? ' (counts as a write)' : '';
}
