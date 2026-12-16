import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import {
  saveSuggestedRules,
  suggestServerRules,
  type CodePreset,
} from '../api';

const outcomes = {
  allow: 'Runs',
  require_approval: 'Needs approval',
  deny: 'Blocked',
};

@customElement('code-rule-presets')
export class CodeRulePresets extends LitElement {
  @property() serverId = '';
  @property() toolName = '';
  @property({ attribute: false }) presets: CodePreset[] = [];
  @state() private saving = '';
  @state() private error = '';

  static styles = css`
    section {
      padding: var(--sl-spacing-small) 0;
      border-top: 1px solid var(--console-hairline);
    }
    p {
      margin: 0 0 var(--sl-spacing-small);
    }
    h4 {
      margin: 0;
      font-size: inherit;
    }
    header,
    li {
      display: flex;
      justify-content: space-between;
      gap: var(--sl-spacing-small);
      align-items: baseline;
    }
    code {
      overflow-wrap: anywhere;
    }
    ul {
      padding: 0;
      margin: var(--sl-spacing-x-small) 0;
    }
    li,
    details,
    p {
      font-size: var(--console-text-meta);
    }
    [role='alert'] {
      color: var(--sl-color-danger-600);
    }
  `;

  updated(changed: Map<string, unknown>) {
    if (
      this.toolName &&
      this.serverId &&
      (changed.has('toolName') || changed.has('serverId'))
    ) {
      const { toolName, serverId } = this;
      this.presets = [];
      this.error = '';
      void suggestServerRules(serverId, { codeTool: toolName })
        .then((data) => {
          if (this.toolName === toolName && this.serverId === serverId) {
            this.presets = data.code_presets ?? [];
            if (!this.presets.length)
              this.error = 'No inspection presets are available for this tool.';
          }
        })
        .catch(() => {
          if (this.toolName === toolName && this.serverId === serverId)
            this.error =
              'Could not load inspection presets. Reopen this step to try again.';
        });
    }
  }

  private async add(preset: CodePreset) {
    if (this.saving) return;
    this.saving = preset.name;
    this.error = '';
    try {
      const results = await saveSuggestedRules(this.serverId, preset.rules);
      this.dispatchEvent(
        new CustomEvent('code-rules-added', {
          detail: { results },
          bubbles: true,
          composed: true,
        })
      );
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Rules could not be saved.';
    } finally {
      this.saving = '';
    }
  }

  render() {
    if (!this.presets.length)
      return this.error ? html`<p role="alert">${this.error}</p>` : nothing;
    return html`
      <p>Anything Preloop cannot read for certain is treated as a write.</p>
      ${
        this.presets.some((p) => p.rules.some((r) => r.enable_fetch_inspection))
          ? html`<p>
              Adding a preset enables JavaScript fetch inspection on this tool.
            </p>`
          : nothing
      }
      ${this.presets.map(
        (preset) =>
          html`<section>
            <header>
              <h4>${preset.name}</h4>
              <sl-button
                size="small"
                aria-label=${`Add ${preset.name} for ${preset.tool}`}
                ?disabled=${!!this.saving}
                @click=${() => this.add(preset)}
                >Add</sl-button
              >
            </header>
            ${
              preset.rules.some((rule) => rule.expression === 'sql.read_only')
                ? html`<p>
                    By default, reads can call user-defined functions. Known
                    side effects need approval.
                  </p>`
                : preset.rules.some(
                      (rule) => rule.expression === 'sql.strict_read_only'
                    )
                  ? html`<p>
                      Reads also need approval for any function outside the
                      known-pure list.
                    </p>`
                  : nothing
            }
            <ul>
              ${preset.rules.map((r) => html`<li><code>${r.expression}</code> ${outcomes[r.action]}</li>`)}
            </ul>
            <details>
              <summary>Example calls for ${preset.tool}</summary>
              <ul>
                ${preset.checks.map(
                  (check) =>
                    html`<li>
                      ${check.label}<span
                        >${outcomes[check.matches[0]?.action ?? 'allow']}</span
                      >
                    </li>`
                )}
              </ul>
            </details>
          </section>`
      )}
      ${this.error ? html`<p role="alert">${this.error}</p>` : nothing}
    `;
  }
}
