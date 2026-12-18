import { css, html, nothing } from 'lit';
import type { PolicyToolMatch } from '../api';

export const toolMatchStyles = css`
  .tool-matches {
    margin: 0.75rem 0;
    padding: 0.75rem;
    border: 1px solid var(--sl-color-neutral-300);
    border-radius: var(--sl-border-radius-medium);
    font-size: var(--sl-font-size-small);
  }
  .tool-matches ul {
    list-style: none;
    padding: 0;
    margin: 0.4rem 0 0;
    max-height: 14rem;
    overflow: auto;
  }
  .tool-matches li {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.25rem 0.5rem;
    padding: 0.3rem 0;
    overflow-wrap: anywhere;
  }
  .tool-matches code {
    flex: 1;
    min-width: 8rem;
  }
  .tool-matches [role='alert'] {
    flex-basis: 100%;
    font-weight: 600;
    color: var(--sl-color-warning-700);
  }
`;

/** Show selected targets once per action, with risky allows first. */
export function toolMatchPreview(matches: PolicyToolMatch[]) {
  if (!matches.length) return nothing;
  const unique = new Map(
    matches.map((m) => [JSON.stringify([m.server, m.tool, m.action]), m])
  );
  const rows = [...unique.values()].sort(
    (a, b) => Number(!!b.write_warning) - Number(!!a.write_warning)
  );
  const count = new Set(rows.map((m) => JSON.stringify([m.server, m.tool])))
    .size;
  return html`<section class="tool-matches" data-testid="tool-matches">
    <strong>Matched tools (${count})</strong>
    <ul>
      ${rows.map(
        (m) =>
          html`<li>
            <span>${m.server} /</span>
            <code>${m.tool}</code>
            <span
              >${m.action === 'require_approval' ? 'Require approval' : m.action === 'allow' ? 'Allow' : m.action}</span
            >
            ${
              m.action === 'allow' && m.write_warning
                ? html`<span role="alert"
                    >May change data · ${m.write_warning}</span
                  >`
                : nothing
            }
          </li>`
      )}
    </ul>
  </section>`;
}
