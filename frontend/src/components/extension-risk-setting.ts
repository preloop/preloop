import { css, html, LitElement, nothing } from 'lit';
import { customElement, property, state } from 'lit/decorators.js';
import '@shoelace-style/shoelace/dist/components/option/option.js';
import '@shoelace-style/shoelace/dist/components/select/select.js';
import '@shoelace-style/shoelace/dist/components/switch/switch.js';
import {
  getRiskSettings,
  updateRiskSettings,
  type RiskSettings,
} from '../extension-risk-api';

/** The picker's value for "no choice": the account's default model. */
const DEFAULT = 'default';

/**
 * "Risk check of extensions", beside the setting that collects their text:
 * which model reads it, and whether it reads new changes on its own. Off
 * until somebody turns it on.
 */
@customElement('extension-risk-setting')
export class ExtensionRiskSetting extends LitElement {
  @property({ attribute: false }) loader = getRiskSettings;
  @property({ attribute: false }) saver = updateRiskSettings;
  @state() private value?: RiskSettings;
  @state() private saving = false;
  @state() private error = '';

  static styles = css`
    :host {
      display: block;
      margin-top: 1rem;
      font-size: var(--console-text-body);
    }
    .card {
      border: 1px solid var(--sl-color-neutral-300);
      border-radius: 16px;
      padding: 1rem 1.25rem;
    }
    h2 {
      margin: 0;
      font: inherit;
      font-weight: 700;
    }
    .meta {
      color: var(--console-meta-color);
      font-size: var(--console-text-meta);
      margin: 4px 0 0;
      max-width: 720px;
    }
    sl-switch {
      margin-top: 0.75rem;
    }
    sl-select {
      max-width: 28rem;
      margin-top: 0.75rem;
    }
    sl-select::part(form-control-label) {
      font-size: var(--console-text-meta);
    }
  `;

  connectedCallback(): void {
    super.connectedCallback();
    void this.load();
  }

  private async load(): Promise<void> {
    try {
      this.value = await this.loader();
      await this.updateComplete;
      // The page scrolled to its linked section before this card had content.
      if (this.id && window.location.hash === `#${this.id}`)
        this.scrollIntoView({ block: 'start' });
    } catch {
      // A server without the setting shows no card.
    }
  }

  private async save(update: Parameters<typeof updateRiskSettings>[0]) {
    this.saving = true;
    this.error = '';
    try {
      this.value = await this.saver(update);
      return true;
    } catch (error) {
      this.error =
        error instanceof Error ? error.message : 'Could not save the setting.';
      return false;
    } finally {
      this.saving = false;
    }
  }

  private get selected(): string {
    const { value } = this;
    return value?.models.some(({ id }) => id === value.ai_model_id)
      ? value.ai_model_id!
      : DEFAULT;
  }

  private renderModel(value: RiskSettings): unknown {
    return html`${
      value.can_edit
        ? html`<sl-select
            label="Model that checks"
            size="small"
            hoist
            .value=${this.selected}
            ?disabled=${this.saving}
            @sl-change=${async (event: Event) => {
              const control = event.target as HTMLInputElement;
              const id = control.value;
              if (id === this.selected) return;
              if (
                !(await this.save({
                  ai_model_id: id === DEFAULT ? null : id,
                }))
              )
                control.value = this.selected;
            }}
          >
            <sl-option value=${DEFAULT}
              >${`Account default model (${value.default_model_name ?? 'none yet'})`}</sl-option
            >
            ${value.models.map(
              (model) =>
                html`<sl-option value=${model.id}
                  >${model.name} · ${model.provider_name}</sl-option
                >`
            )}
          </sl-select>`
        : html`<p class="meta">
            Model that checks: ${value.effective_model_name ?? 'none yet'}
          </p>`
    }
    ${
      value.model_state === 'unavailable'
        ? html`<p class="meta" data-fallback>
            ${value.chosen_model_name ?? 'The chosen model'} cannot be used
            right now, so
            ${value.default_model_name ? `the account’s default model (${value.default_model_name}) checks` : 'nothing is checked'}.
          </p>`
        : nothing
    }
    ${
      value.effective_model_name
        ? nothing
        : html`<p class="meta">
            No model here can check.
            <a href="/console/models">Add one with its own API key</a>.
          </p>`
    }`;
  }

  render(): unknown {
    const { value } = this;
    if (!value) return nothing;
    return html`<section class="card" aria-labelledby="risk-title">
      <h2 id="risk-title">Risk check of extensions</h2>
      <p class="meta">
        A model reads the stored text of new and changed skills, plugins, hooks,
        commands and subagents, without the secrets that devices remove, and
        points out risks in the Inbox. It never approves anything. The calls
        show in Spend as Extension risk checks.
      </p>
      <sl-switch
        ?checked=${value.auto_check}
        ?disabled=${this.saving || !value.can_edit || (!value.auto_check && !value.can_turn_on)}
        @sl-change=${async (event: Event) => {
          const control = event.target as HTMLInputElement;
          if (!(await this.save({ auto_check: control.checked })))
            control.checked = value.auto_check;
        }}
        >Check new changes automatically</sl-switch
      >
      <p class="meta">
        ${value.auto_check ? 'Each version is checked once, when a device reports it.' : 'Off: nothing is sent until somebody starts a check in the Inbox.'}
        ${value.can_edit && !value.can_turn_on && !value.auto_check ? 'Turning it on also needs permission to manage agents.' : nothing}
      </p>
      ${this.renderModel(value)}
      ${this.error ? html`<p class="meta" role="alert">${this.error}</p>` : nothing}
    </section>`;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    'extension-risk-setting': ExtensionRiskSetting;
  }
}
