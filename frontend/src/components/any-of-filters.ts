import { html, nothing } from 'lit';

/** One repeated bookmark key and the readable name of each value. */
export interface AnyOfGroup {
  key: string;
  label: string;
  values: { value: string; label: string }[];
}

/**
 * Show every value of a repeated filter so none is dropped silently. Values of
 * one group match any of them; groups must all match.
 */
export function anyOfLine(
  groups: AnyOfGroup[],
  remove: (key: string, value: string) => void
): unknown {
  if (!groups.length) return nothing;
  return html`<div class="bar any-of" role="group" aria-label="Several values">
    ${groups.map(
      (group) =>
        html`<span
          class="any-of-group"
          style="display:inline-flex;flex-wrap:wrap;align-items:center;gap:var(--sl-spacing-2x-small)"
          >${group.label}:
          ${group.values.map(
            (v, i) =>
              html`${i ? html`<span class="any-of-or" style="color:var(--sl-color-neutral-600)">or</span>` : nothing}<sl-tag
                  size="small"
                  removable
                  data-any-of=${group.key + '=' + v.value}
                  aria-label=${group.label + ' ' + v.label}
                  @sl-remove=${() => remove(group.key, v.value)}
                  >${v.label}</sl-tag
                >`
          )}</span
        >`
    )}
  </div>`;
}

/** Drop one value of a repeated key and keep the others in order. */
export function withoutValue(url: URL, key: string, value: string): URL {
  const next = new URL(url);
  const kept = next.searchParams.getAll(key).filter((v) => v !== value);
  next.searchParams.delete(key);
  for (const v of kept) next.searchParams.append(key, v);
  return next;
}
