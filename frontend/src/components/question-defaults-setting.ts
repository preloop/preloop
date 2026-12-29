import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import { LitElement, css, html, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import {
  getAccountGovernanceDefaults,
  updateAccountGovernanceDefaults,
} from '../api';
import { getConsoleReaderIdentity } from '../utils/console-auth-identity';

/**
 * Whether an unanswered question may end with the default its agent named.
 * This is the account's own choice; a route can say otherwise.
 */
@customElement('question-defaults-setting')
export class QuestionDefaultsSetting extends LitElement {
  /** False for a reader who may see the setting but not change it. */
  @property({ type: Boolean }) editable = true;
  @state() private allowed?: boolean;
  @state() private saving = false;
  @state() private message = '';
  private generation = 0;

  static styles = css`
    :host {
      display: block;
    }
    small {
      display: block;
      margin-top: var(--sl-spacing-2x-small);
      color: var(--console-help-color);
      font-size: var(--console-text-meta, 13px);
      line-height: 1.45;
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  disconnectedCallback(): void {
    this.generation++;
    super.disconnectedCallback();
  }

  private async load(): Promise<void> {
    const generation = ++this.generation;
    const reader = getConsoleReaderIdentity();
    this.allowed = undefined;
    this.message = '';
    try {
      const { defaults } = await getAccountGovernanceDefaults();
      if (
        generation === this.generation &&
        reader === getConsoleReaderIdentity()
      )
        this.allowed = defaults.question_defaults_on_timeout === true;
    } catch {
      if (generation === this.generation)
        this.message = 'Could not load the account setting for questions.';
    }
  }

  private async toggle(event: Event): Promise<void> {
    const field = event.target as HTMLInputElement;
    const value = field.checked;
    if (this.saving || this.allowed === undefined || value === this.allowed)
      return;
    const generation = this.generation;
    this.saving = true;
    this.message = 'Saving…';
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        question_defaults_on_timeout: value,
      });
      if (generation !== this.generation) return;
      if ((defaults.question_defaults_on_timeout === true) !== value)
        throw new Error('Unconfirmed change');
      this.allowed = value;
      this.message = 'Saved for the account.';
    } catch {
      if (generation !== this.generation) return;
      field.checked = this.allowed;
      this.message =
        'Could not save the account setting. Check your rule permissions.';
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }

  render(): unknown {
    if (this.allowed === undefined)
      return this.message
        ? html`<small role="status">${this.message}</small>`
        : nothing;
    return html`<sl-switch
        size="small"
        ?checked=${this.allowed}
        ?disabled=${this.saving || !this.editable}
        @sl-change=${this.toggle}
        >Let unanswered questions use their default, for the whole
        account</sl-switch
      >
      <small
        >Saved at once, not with this route. Applies to every route set to
        follow the account.</small
      >
      ${this.message ? html`<small role="status">${this.message}</small>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'question-defaults-setting': QuestionDefaultsSetting;
  }
}
