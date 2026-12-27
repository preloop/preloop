import { html, nothing } from 'lit';
import '@shoelace-style/shoelace/dist/components/button/button.js';

export interface SavedBesideDraft {
  /** What changed, such as `rule`. */
  what: string;
  /** The record no longer exists. */
  deleted?: boolean;
  /** Label, the value saved now, and the value in the draft. */
  rows: [string, string, string][];
  /** Omitted when nothing is left to do with the draft. */
  keep?: () => void;
  keepLabel?: string;
  useSaved: () => void;
}

/** What somebody else saved, beside the draft that would overwrite it. */
export function savedBesideDraft(change: SavedBesideDraft): unknown {
  const pair =
    'display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,12rem),1fr));gap:var(--sl-spacing-x-small) var(--sl-spacing-medium);padding-block:var(--sl-spacing-small);border-top:1px solid var(--console-hairline);overflow-wrap:anywhere';
  const small = 'display:block;color:var(--console-meta-color)';
  return html`<section data-conflict aria-labelledby="saved-beside-draft">
    <div role="alert">
      <h2 id="saved-beside-draft">
        ${`Somebody else ${change.deleted ? 'deleted' : 'changed'} this ${change.what}`}
      </h2>
      <p>Your changes are not saved. Your draft is still here.</p>
    </div>
    ${change.rows.map(
      ([label, saved, draft]) =>
        html`<div style=${pair}>
          <strong style="grid-column:1/-1;font-weight:500">${label}</strong>
          ${
            saved === draft
              ? html`<div>
                  <small style=${small}>Saved now and your draft</small>${draft}
                </div>`
              : html`<div><small style=${small}>Saved now</small>${saved}</div>
                  <div><small style=${small}>Your draft</small>${draft}</div>`
          }
        </div>`
    )}
    <div
      style="display:flex;flex-wrap:wrap;gap:var(--sl-spacing-small);margin-block:var(--sl-spacing-small)"
    >
      ${
        change.keep
          ? html`<sl-button size="small" data-keep-mine @click=${change.keep}
              >${change.keepLabel ?? 'Continue with my draft'}</sl-button
            >`
          : nothing
      }
      <sl-button size="small" data-use-saved @click=${change.useSaved}
        >${change.deleted ? 'Close' : 'Use the saved version'}</sl-button
      >
    </div>
  </section>`;
}
