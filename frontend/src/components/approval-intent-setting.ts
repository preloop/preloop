import { LitElement, css, html, nothing, type PropertyValues } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/button/button.js';
import '@shoelace-style/shoelace/dist/components/skeleton/skeleton.js';
import {
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
} from '../api';
import { currentConsoleSession, type ConsoleSession } from '../console-session';
import { hasPermission } from '../permissions';
import type { AccountGovernanceDefaults } from '../types';

type Mode = NonNullable<AccountGovernanceDefaults['justification_mode']>;

/** This setting belongs to the account, independent of the surrounding draft. */
@customElement('approval-intent-setting')
export class ApprovalIntentSetting extends LitElement {
  @property({ attribute: false }) session: ConsoleSession | null =
    currentConsoleSession();
  @state() private mode?: Mode;
  @state() private saving = false;
  @state() private message = '';
  private revision = 0;
  private stop?: () => void;

  private can(permission: string): boolean {
    const s = this.session;
    return (
      !s ||
      (!s.cache.disposed &&
        (!s.enabled || hasPermission(s.permissions, permission)))
    );
  }

  connectedCallback(): void {
    super.connectedCallback();
    if (this.hasUpdated) this.watchSession();
  }

  protected willUpdate(changes: PropertyValues<this>): void {
    if (
      !this.hasUpdated ||
      (changes.has('session') &&
        changes.get('session')?.cache !== this.session?.cache)
    )
      this.watchSession();
  }

  private watchSession(): void {
    this.stop?.();
    this.reset();
    this.stop = this.session?.cache.onDispose(() => this.reset());
    void this.load();
  }

  disconnectedCallback(): void {
    this.stop?.();
    this.reset();
    super.disconnectedCallback();
  }

  private reset(): void {
    ++this.revision;
    this.mode = undefined;
    this.saving = false;
    this.message = '';
  }

  private async load(): Promise<void> {
    if (!this.can('view_policies')) return;
    const revision = ++this.revision;
    this.mode = undefined;
    this.message = '';
    try {
      const { defaults } = await getAccountGovernanceDefaults();
      if (revision === this.revision)
        this.mode = defaults.justification_mode ?? 'off';
    } catch {
      if (revision === this.revision)
        this.message =
          'Ask agents why is unavailable. Check your policy permissions.';
    }
  }

  private async save(event: Event): Promise<void> {
    const field = event.currentTarget as HTMLSelectElement;
    const mode = field.value as Mode;
    if (
      this.saving ||
      mode === this.mode ||
      !this.mode ||
      !this.can('view_policies') ||
      !this.can('manage_policies') ||
      !['off', 'optional', 'required'].includes(mode)
    ) {
      if (this.mode) field.value = this.mode;
      return;
    }
    const revision = this.revision;
    this.saving = true;
    this.message = 'Saving account default…';
    this.dispatchEvent(
      new CustomEvent('setting-pending', { bubbles: true, detail: true })
    );
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        justification_mode: mode,
      });
      if (revision !== this.revision) return;
      if (defaults.justification_mode !== mode)
        throw new Error('Unconfirmed change');
      this.mode = mode;
      field.value = mode;
      this.session?.cache.invalidate('tool.defaults', 'native.defaults');
      this.message = 'Account default saved.';
    } catch {
      if (revision !== this.revision) return;
      field.value = this.mode;
      this.message =
        'Could not save the account default. Check your policy permissions.';
    } finally {
      if (revision === this.revision) {
        this.saving = false;
        this.dispatchEvent(
          new CustomEvent('setting-pending', { bubbles: true, detail: false })
        );
      }
    }
  }

  render(): unknown {
    if (!this.can('view_policies')) return nothing;
    const editable = this.can('manage_policies');
    const help = this.session?.enabled
      ? (editable
          ? 'Saves immediately for the whole account, even if you cancel this draft.'
          : 'Account default. You need permission to manage policies to change it.') +
        ' Per-tool settings override this default for MCP approvals.'
      : 'Saves immediately for all tools in this account that can need approval. Per-tool choices take precedence.';
    return html`${
        this.mode
          ? html`<sl-select
              label="Ask agents why"
              hoist
              .value=${this.mode}
              ?disabled=${this.saving || !editable}
              @sl-change=${this.save}
              help-text=${help}
            >
              <sl-option value="off">Off</sl-option>
              <sl-option value="optional">Optional</sl-option>
              <sl-option value="required">Required</sl-option>
            </sl-select>`
          : this.session?.enabled && !this.message
            ? html`<sl-skeleton
                effect="none"
                aria-label="Loading account default"
              ></sl-skeleton>`
            : nothing
      }
      <span role="status">${this.message}</span>
      ${!this.mode && this.message && this.session?.enabled ? html`<sl-button size="small" @click=${this.load}>Retry</sl-button>` : nothing}`;
  }
  static styles = css`
    :host {
      display: block;
      margin-block: var(--sl-spacing-medium);
      font-size: var(--console-text-body);
    }
    span,
    sl-select::part(form-control-help-text) {
      font-size: var(--console-text-meta);
      color: var(--console-meta-color);
    }
    @media (pointer: coarse), (max-width: 767px) {
      sl-select::part(combobox),
      sl-button::part(base) {
        min-height: 44px;
      }
    }
  `;
}
