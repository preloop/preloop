import { css, html, nothing, type TemplateResult } from 'lit';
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
    max-height: 22rem;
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
  .tool-matches .disabled {
    padding: 0.1rem 0.35rem;
    background: var(--sl-color-neutral-100);
    border-radius: var(--sl-border-radius-small);
    color: var(--sl-color-neutral-800);
  }
  .tool-matches p {
    margin: 0.4rem 0 0;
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

const decisions: Record<string, string> = {
  require_approval: 'Require approval',
  allow: 'Allow',
  deny: 'Block',
  unmatched: 'No matching rule',
};

/** Show one row per tool, keeping conditional outcomes and risky allows visible. */
export function toolMatchPreview(
  matches: PolicyToolMatch[]
): TemplateResult | typeof nothing {
  if (!matches.length) return nothing;
  const grouped = new Map<string, PolicyToolMatch[]>();
  for (const match of matches) {
    const key = JSON.stringify([match.server, match.tool]);
    const group = grouped.get(key) ?? [];
    group.push(match);
    grouped.set(key, group);
  }
  const rows = [...grouped.values()]
    .map((group) => ({
      ...group[0],
      warning: group.find((m) => m.action === 'allow' && m.write_warning)
        ?.write_warning,
      actions: [...new Set(group.map((m) => decisions[m.action] ?? m.action))],
      conditional: group.some((m) => m.conditional),
    }))
    .sort((a, b) => Number(!!b.warning) - Number(!!a.warning));
  const gaps = rows.some((row) => row.action === 'unmatched');
  return html`<section class="tool-matches" data-testid="tool-matches">
    <strong
      >${gaps ? 'Tools reviewed' : 'Matched tools'} (${rows.length})</strong
    >
    ${
      rows.some((row) => row.enabled === false)
        ? html`<p>Rules for disabled tools apply when you enable them.</p>`
        : nothing
    }
    <ul>
      ${rows.map(
        (row) =>
          html`<li>
            <span>${row.server} /</span>
            <code>${row.tool}</code>
            ${
              row.enabled === false
                ? html`<span class="disabled">Disabled</span>`
                : nothing
            }
            ${
              row.shadowed
                ? html`<span class="disabled">Name conflict</span>`
                : nothing
            }
            <span
              >${row.actions.join(' / ')}${row.conditional ? ' (conditional)' : ''}</span
            >
            ${
              row.warning
                ? html`<span role="alert"
                    >May change data · ${row.warning}</span
                  >`
                : nothing
            }
          </li>`
      )}
    </ul>
  </section>`;
}
