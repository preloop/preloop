import { LitElement, css, html, nothing } from 'lit';
import { customElement, property } from 'lit/decorators.js';
import type { NotificationPolicy } from '../types';

const channels = {
  mobile_push: 'Mobile push',
  slack: 'Slack',
  mattermost: 'Mattermost',
  teams: 'Teams',
  discord: 'Discord',
  email: 'Email',
};
const kinds = {
  approval: 'Tool approvals',
  mcp: 'MCP tools',
  native: 'Native tools',
  tool_review: 'New tool reviews',
  sensitive: 'Sensitive data holds',
  model_hold: 'Model holds',
  maintenance: 'Security maintenance',
  note: 'Note consent',
  ask_user: 'Questions',
  multi_question: 'Multiple questions',
  request_approval: 'Approval requests',
  owner_consent: 'Owner consent',
  desktop_control: 'Desktop control',
  worker_question: 'Worker questions',
  review: 'Extension reviews',
  proposal: 'Rule proposals',
  access: 'Access requests',
  connection: 'Connection requests',
  step: 'Assigned steps',
  governor: 'Held flows',
  agent_review: 'Agent reviews',
  handoff: 'Plan handoffs',
  pricing: 'Pricing reviews',
  report_review: 'Report proposals',
  pickup: 'Answers awaiting pickup',
  sign_in: 'Sign-in required',
};

/** Edits only explicit choices. Clearing a field restores inheritance. */
@customElement('notification-policy')
export class NotificationPolicyEditor extends LitElement {
  @property({ attribute: false }) value: NotificationPolicy | null = null;
  @property() scope = 'route';
  @property({ type: Boolean }) disabled = false;
  static styles = css`
    :host {
      display: block;
      font-size: var(--sl-font-size-small);
      margin-block: 1rem;
    }
    summary {
      cursor: pointer;
      font-weight: 600;
    }
    p {
      line-height: 1.5;
      color: var(--console-help-color, var(--sl-color-neutral-600));
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr));
      gap: 12px;
    }
    label {
      display: grid;
      gap: 4px;
    }
    input,
    select {
      color: inherit;
      background: var(--sl-input-background-color);
      border: 1px solid var(--sl-input-border-color);
      border-radius: var(--sl-border-radius-medium);
      padding: 8px;
      min-width: 0;
      font: inherit;
    }
    [role='status'] {
      color: var(--sl-color-warning-600);
    }
  `;
  private updateField(key: string, field: 'delays' | 'alerts', value: string) {
    const data: Record<string, number | boolean> = { ...this.value?.[field] };
    if (value === '') delete data[key];
    else data[key] = field === 'delays' ? Number(value) : value === 'on';
    this.value = { ...this.value, [field]: data };
    this.dispatchEvent(
      new CustomEvent('policy-change', {
        detail: this.value,
        bubbles: true,
        composed: true,
      })
    );
  }
  render() {
    const inherited =
      this.scope === 'account'
        ? 'Default'
        : this.scope === 'flow'
          ? 'Use route or account'
          : 'Use account setting';
    const off = Object.entries(kinds).filter(
      ([id]) => this.value?.alerts?.[id] === false
    );
    return html`<details>
        <summary>Notification order and timing</summary>
        <p>
          Set seconds from the request to each alert. Zero sends immediately.
          Equal times send together. Leave blank to inherit. An answer stops
          later alerts. Personal switches and mutes still apply.
        </p>
        <div class="grid">
          ${Object.entries(channels).map(
            ([id, label]) =>
              html` <label
                >${label}<input
                  type="number"
                  min="0"
                  max="3600"
                  step="1"
                  name=${id}
                  placeholder=${inherited}
                  ?disabled=${this.disabled}
                  .value=${String(this.value?.delays?.[id] ?? '')}
                  @change=${(event: Event) => {
                    const field = event.target as HTMLInputElement;
                    if (field.reportValidity())
                      this.updateField(id, 'delays', field.value);
                    else field.value = String(this.value?.delays?.[id] ?? '');
                  }}
              /></label>`
          )}
        </div>
        <p>Choose which requests send alerts.</p>
        <div class="grid">
          ${Object.entries(kinds).map(
            ([id, label]) =>
              html` <label
                >${label}<select
                  name=${id}
                  ?disabled=${this.disabled}
                  @change=${(e: Event) => this.updateField(id, 'alerts', (e.target as HTMLSelectElement).value)}
                >
                  <option
                    value=""
                    ?selected=${this.value?.alerts?.[id] == null}
                  >
                    ${inherited}
                  </option>
                  <option
                    value="on"
                    ?selected=${this.value?.alerts?.[id] === true}
                  >
                    On
                  </option>
                  <option
                    value="off"
                    ?selected=${this.value?.alerts?.[id] === false}
                  >
                    Off
                  </option>
                </select></label
              >`
          )}
        </div>
      </details>
      ${off.length ? html`<p role="status">No alert for ${off.map(([, label]) => label.toLowerCase()).join(', ')}. These requests still appear in the Inbox.</p>` : nothing}`;
  }
}
