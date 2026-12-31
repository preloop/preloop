import { confirmScriptReplacement, scriptLimit } from './script-preset';
import { canReviewToolRule } from '../utils/rule-authority';
import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import { hasPermission } from '../permissions';
import type { ConsoleSession } from '../console-session';
import type { EditorSession } from '../utils/editor-session';
import {
  saveSuggestedRules,
  ShadowedPresetError,
  type BlanketRemovals,
  suggestServerRules,
  type CodePreset,
} from '../api';

const scriptConditions = new Map([
  ['code.writes', 'Write or unreadable script'],
  ['code.read_only', 'Read-only script'],
  ['code.requests.exists(r, r.method == "DELETE")', 'Script sends DELETE'],
  ['true', 'Every script'],
]);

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
  @property({ attribute: false }) editorSession?: EditorSession;
  /** Only offer JS presets for a verified executor route. */
  @property() scriptProfile?: 'cloudflare' | 'fetch' | 'unsupported' | null;
  @property({ attribute: false }) session?: ConsoleSession;
  @property({ attribute: false }) verify?: (
    preset: CodePreset
  ) => Promise<boolean>;
  @state() private workflow?: string | null;
  @state() private saved?: CodePreset;
  @state() private confirmed = false;
  @state() private loading = false;
  private read?: AbortController;
  @state() private saving = '';
  @state() private error = '';

  static styles = css`
    :host([hidden]) {
      display: none;
    }
    .inspection {
      overflow-wrap: anywhere;
      font-size: var(--console-text-body);
      line-height: 1.5;
    }
    .inspection summary {
      cursor: pointer;
      color: var(--console-link-color);
      padding-block: var(--sl-spacing-x-small);
    }
    .inspection > summary {
      font-weight: 500;
    }
    .script-row {
      overflow-wrap: anywhere;
      display: grid;
      grid-template-columns: minmax(0, 1fr) auto;
      gap: 0 var(--sl-spacing-small);
      margin-block: var(--sl-spacing-small);
    }
    .script-row code {
      grid-column: 1 / -1;
      color: var(--console-meta-color);
      font-size: 0.92em;
    }
    h3 {
      overflow-wrap: anywhere;
      font-size: var(--console-text-body);
    }
    .inspection li span {
      flex-shrink: 0;
    }
    .inspection p {
      color: var(--console-meta-color);
    }
    .inspection [role='alert'] {
      color: var(--sl-color-danger-600);
    }
    @media (pointer: coarse), (max-width: 767px) {
      .inspection summary,
      sl-button::part(base) {
        box-sizing: border-box;
        min-height: 44px;
        align-content: center;
      }
    }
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

  protected willUpdate(changed: PropertyValues<this>): void {
    if (
      this.toolName &&
      this.serverId &&
      (changed.has('toolName') ||
        changed.has('serverId') ||
        (changed.has('session') &&
          changed.get('session')?.cache !== this.session?.cache))
    ) {
      void this.load();
    }
  }

  disconnectedCallback(): void {
    this.read?.abort();
    super.disconnectedCallback();
  }

  private permitted(): boolean {
    const s = this.session;
    return (
      !s ||
      (s.enabled &&
        !s.cache.disposed &&
        canReviewToolRule(s.permissions) &&
        ['view_tools', 'view_policies'].every((p) =>
          hasPermission(s.permissions, p)
        ))
    );
  }

  private async load(): Promise<void> {
    this.read?.abort();
    const { signal } = (this.read = new AbortController());
    if (this.session) this.hidden = false;
    this.error = '';
    this.saved = undefined;
    this.confirmed = false;
    this.presets = [];
    if (!this.permitted()) return;
    this.loading = true;
    try {
      const data = await suggestServerRules(this.serverId, {
        codeTool: this.toolName,
        signal,
      });
      if (signal.aborted || !this.permitted()) return;
      const choices = data.code_presets ?? [];
      if (this.session) {
        if (data.server_id !== this.serverId) return;
        this.workflow = data.workflow;
        this.presets = choices.filter((p) => {
          if (this.scriptProfile) {
            if (
              p.tool !== this.toolName ||
              p.rules.some((r) => r.tool !== p.tool)
            )
              return false;
            const steps = p.rules.map((r) => [r.action, r.expression]);
            const reads = [
              ['require_approval', 'code.writes'],
              ['allow', 'code.read_only'],
            ];
            const deletes = [
              'deny',
              'code.requests.exists(r, r.method == "DELETE")',
            ];
            const approved = [
              [['require_approval', 'true']],
              reads,
              [deletes, ...reads],
            ];
            return (
              approved.some(
                (pattern) => JSON.stringify(steps) === JSON.stringify(pattern)
              ) &&
              p.rules.every(
                (r) =>
                  !!r.enable_fetch_inspection ===
                  (this.scriptProfile === 'unsupported')
              )
            );
          }
          const [hold, allow] = p.rules;
          return (
            p.tool === this.toolName &&
            p.rules.length === 2 &&
            p.rules.every(
              (r) => r.tool === p.tool && !r.enable_fetch_inspection
            ) &&
            hold.action === 'require_approval' &&
            allow.action === 'allow' &&
            ((hold.expression === 'sql.writes' &&
              allow.expression === 'sql.read_only') ||
              (hold.expression === '!sql.strict_read_only' &&
                allow.expression === 'sql.strict_read_only'))
          );
        });
      } else {
        this.presets = choices;
        if (!choices.length)
          this.error = 'No inspection presets are available for this tool.';
      }
    } catch {
      if (!signal.aborted) this.error = 'Could not load inspection presets.';
    } finally {
      if (!signal.aborted) {
        this.loading = false;
        if (this.session) this.hidden = !this.presets.length && !this.error;
      }
    }
  }

  private pending(name: string): void {
    this.saving = name;
    if (this.session)
      this.dispatchEvent(
        new CustomEvent('setting-pending', { bubbles: true, detail: !!name })
      );
  }

  private async add(preset: CodePreset): Promise<void> {
    if (
      this.saving ||
      this.saved ||
      !this.permitted() ||
      !this.presets.includes(preset)
    )
      return;
    this.pending(preset.name);
    this.error = '';
    const { editorSession, serverId, toolName } = this;
    const verified = async (): Promise<boolean> =>
      (!editorSession || (await editorSession.verified())) &&
      editorSession === this.editorSession &&
      this.isConnected &&
      this.permitted() &&
      this.serverId === serverId &&
      this.toolName === toolName &&
      this.presets.includes(preset);
    try {
      if (!(await verified())) return;
      const save = (removals?: BlanketRemovals) =>
        saveSuggestedRules(serverId, preset.rules, undefined, undefined, {
          retryAuth: false,
          removals,
        });
      let results;
      try {
        results = await save();
      } catch (error) {
        if (!(error instanceof ShadowedPresetError)) throw error;
        if (
          !(await verified()) ||
          !(await confirmScriptReplacement(error.blockers)) ||
          !(await verified())
        )
          return;
        results = await save(error.blockers);
      }
      if (!(await verified())) return;
      this.dispatchEvent(
        new CustomEvent('code-rules-added', {
          detail: { results },
          bubbles: true,
          composed: true,
        })
      );
      if (this.session) {
        this.saved = preset;
        await this.checkSaved(preset);
      }
    } catch (error) {
      if (!(await verified())) return;
      this.error = this.session
        ? 'Could not save the preset. Check your access and try Add again.'
        : error instanceof Error
          ? error.message
          : 'Rules could not be saved.';
    } finally {
      this.pending('');
    }
  }

  private async retryCheck(): Promise<void> {
    if (!this.saved || this.saving || !this.permitted()) return;
    this.pending(this.saved.name);
    await this.checkSaved(this.saved);
    this.pending('');
  }

  private async checkSaved(preset: CodePreset): Promise<void> {
    this.error = '';
    try {
      this.confirmed = !!(await this.verify?.(preset));
      if (!this.confirmed)
        this.error =
          'Could not confirm the saved rule order. Check the rules before continuing.';
    } catch {
      this.error =
        'Could not read the saved rules. Check again before continuing.';
    }
  }

  render(): unknown {
    if (!this.permitted()) return nothing;
    if (!this.presets.length) {
      if (this.error)
        return html`<p role="alert">
          ${this.error}
          <sl-button size="small" @click=${this.load}>Retry</sl-button>
        </p>`;
      return this.session && this.loading
        ? html`<sl-skeleton effect="none"></sl-skeleton>`
        : nothing;
    }
    if (!this.session) {
      const byTool = new Map<string, CodePreset[]>();
      for (const preset of this.presets) {
        const group = byTool.get(preset.tool) ?? [];
        group.push(preset);
        byTool.set(preset.tool, group);
      }
      return Array.from(
        byTool,
        ([tool, presets]) => html`
          <h3>${this.heading(presets)} · ${tool}</h3>
          ${this.choices(presets)}
        `
      );
    }
    return html`<details class="inspection">
      <summary>${this.heading(this.presets)}</summary>
      <p>
        <strong>Add</strong> saves the listed rules immediately for
        <strong>${this.toolName}</strong>. Your draft stays separate. Earlier
        rules can decide the call before this preset runs.
      </p>
      <p>
        ${
          !this.workflow
            ? 'No default route. Check approval routing before adding a preset.'
            : hasPermission(this.session.permissions, 'view_approvals')
              ? 'Default approval route · ' + this.workflow
              : 'Uses the default approval route.'
        }
      </p>
      ${this.choices(this.presets)}
      ${this.confirmed ? html`<p role="status">${this.scriptProfile ? 'Saved rules verified in order.' : 'Approval and allow rules verified in order.'} Review your draft again before saving.</p>` : nothing}
      ${this.saved && this.error ? html`<sl-button size="small" @click=${this.retryCheck}>Check again</sl-button>` : nothing}
    </details>`;
  }

  private isScript(presets: CodePreset[]): boolean {
    return (
      !!this.scriptProfile ||
      presets.some((p) =>
        p.rules.some((r) => r.expression?.startsWith('code.'))
      )
    );
  }

  private heading(presets: CodePreset[]): string {
    return this.isScript(presets)
      ? 'Script inspection presets'
      : 'SQL inspection presets';
  }

  private choices(presets: CodePreset[]): unknown {
    return html`
      ${
        this.isScript(presets)
          ? html`<p>
                One decision covers the entire script. The provider runs it.
                Preloop cannot stop individual requests inside the provider.
              </p>
              <p>${scriptLimit}</p>`
          : html`<p>
              Anything Preloop cannot read for certain is treated as a write.
            </p>`
      }
      ${
        presets.some((p) => p.rules.some((r) => r.enable_fetch_inspection))
          ? html`<p>
              Adding a preset enables JavaScript fetch inspection on this tool.
            </p>`
          : nothing
      }
      ${presets.map(
        (preset) =>
          html`<section>
            <header>
              <h4>${preset.name}</h4>
              <sl-button
                size="small"
                aria-label=${`Add ${preset.name} for ${preset.tool}`}
                ?disabled=${!!this.saving || !!this.saved}
                @click=${() => this.add(preset)}
                >${this.saving === preset.name ? 'Saving…' : 'Add'}</sl-button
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
              ${preset.rules.map((r) => {
                const label = scriptConditions.get(r.expression ?? '');
                return label
                  ? html`<li class="script-row">
                      <span>${label}</span>
                      <strong>${outcomes[r.action]}</strong>
                      <code>${r.expression}</code>
                    </li>`
                  : html`<li>
                      <code>${r.expression}</code> ${outcomes[r.action]}
                    </li>`;
              })}
            </ul>
            <details>
              <summary>Example calls for ${preset.tool}</summary>
              <ul>
                ${preset.checks.map(
                  (check) =>
                    html`<li>
                      ${check.label}<span
                        >${!check.matches.length ? 'Cannot tell yet' : outcomes[check.matches[0].action]}</span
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
