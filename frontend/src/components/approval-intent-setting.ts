import { LitElement, css, html, nothing } from 'lit';
import { customElement, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import {
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
} from '../api';
import type { AccountGovernanceDefaults } from '../types';

type Mode = NonNullable<AccountGovernanceDefaults['justification_mode']>;

/** This setting belongs to the account, independent of the surrounding draft. */
@customElement('approval-intent-setting')
export class ApprovalIntentSetting extends LitElement {
  @state() private mode?: Mode;
  @state() private saving = false;
  @state() private message = '';
  private revision = 0;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(): Promise<void> {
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
    if (this.saving || mode === this.mode || !this.mode) return;
    this.saving = true;
    this.message = 'Saving account default…';
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        justification_mode: mode,
      });
      if (defaults.justification_mode !== mode)
        throw new Error('Unconfirmed change');
      this.mode = mode;
      this.message = 'Account default saved.';
    } catch {
      field.value = this.mode;
      this.message =
        'Could not save the account default. Check your policy permissions.';
    } finally {
      this.saving = false;
    }
  }

  render() {
    return html`${
        this.mode
          ? html`<sl-select
              label="Ask agents why"
              hoist
              .value=${this.mode}
              ?disabled=${this.saving}
              @sl-change=${this.save}
              help-text="Saves immediately for all tools in this account that can need approval. Per-tool choices take precedence."
            >
              <sl-option value="off">Off</sl-option>
              <sl-option value="optional">Optional</sl-option>
              <sl-option value="required">Required</sl-option>
            </sl-select>`
          : nothing
      } <span role="status">${this.message}</span>`;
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
  `;
}
