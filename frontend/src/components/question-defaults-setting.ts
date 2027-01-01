import './notification-policy';
import type { NotificationPolicy } from '../types';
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
  @state() private alerts: NotificationPolicy | null = null;
  @state() private wake = true;
  @state() private allowed?: boolean;
  @state() private saving = false;
  @state() private message = '';
  private generation = 0;

  static styles = css`
    :host {
      display: block;
    }
    sl-switch[data-wake] {
      display: block;
      margin-top: var(--sl-spacing-medium, 16px);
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
      ) {
        this.wake = defaults.wake_after_approval !== false;
        this.allowed = defaults.question_defaults_on_timeout === true;
        this.alerts = defaults.notification_policy ?? null;
      }
    } catch {
      if (generation === this.generation)
        this.message = 'Could not load the account setting for questions.';
    }
  }

  private async toggle(
    event: Event,
    key:
      | 'question_defaults_on_timeout'
      | 'wake_after_approval' = 'question_defaults_on_timeout'
  ): Promise<void> {
    const field = event.target as HTMLInputElement;
    const value = field.checked;
    const previous = key === 'wake_after_approval' ? this.wake : this.allowed;
    if (
      this.saving ||
      !this.editable ||
      previous === undefined ||
      value === previous
    )
      return;
    const generation = this.generation;
    this.saving = true;
    this.message = 'Saving…';
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        [key]: value,
      });
      if (generation !== this.generation) return;
      if (defaults[key] !== value) throw new Error('Unconfirmed change');
      if (key === 'wake_after_approval') this.wake = value;
      else this.allowed = value;
      this.message = 'Saved for the account.';
    } catch {
      if (generation !== this.generation) return;
      field.checked = previous;
      this.message =
        'Could not save the account setting. Check your rule permissions.';
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }

  private async savePolicy(event: CustomEvent<NotificationPolicy>) {
    const generation = this.generation;
    if (this.saving || !this.editable) return;
    this.saving = true;
    try {
      const { defaults } = await updateAccountGovernanceDefaults({
        notification_policy: event.detail,
      });
      if (generation !== this.generation) return;
      this.alerts = defaults.notification_policy ?? null;
      this.message = 'Saved for the account.';
    } catch {
      if (generation === this.generation) {
        (
          event.target as import('./notification-policy').NotificationPolicyEditor
        ).value = this.alerts;
        this.message = 'Could not save notification settings.';
      }
    } finally {
      if (generation === this.generation) this.saving = false;
    }
  }

  render(): unknown {
    if (this.allowed === undefined)
      return this.message
        ? html`<small role="status">${this.message}</small>`
        : nothing;
    return html`<h4>Account defaults</h4>
      <notification-policy
        scope="account"
        .value=${this.alerts}
        ?disabled=${this.saving || !this.editable}
        @policy-change=${this.savePolicy}
      ></notification-policy>
      <sl-switch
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
      <sl-switch
        data-wake
        size="small"
        ?checked=${this.wake}
        ?disabled=${this.saving || !this.editable}
        @sl-change=${(event: Event) => this.toggle(event, 'wake_after_approval')}
        >Allow session wake across the account</sl-switch
      >
      <small
        >Saved immediately. Off overrides every route. A waiting caller can
        still collect its decision.</small
      >
      ${this.message ? html`<small role="status">${this.message}</small>` : nothing}`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'question-defaults-setting': QuestionDefaultsSetting;
  }
}
